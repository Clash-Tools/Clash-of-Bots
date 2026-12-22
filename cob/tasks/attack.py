"""Attack: deploy the army just outside one edge of the base, fire hero abilities, cast spells, end
the battle.

Starts on a confirmed ATTACK_SEARCH screen (SearchTask.run(dry_run=False)). Order: troops (until
each card greys out), then single units (siege, heroes, clan castle). A second tap on each single
card fires hero abilities, then spells are cast a little inside the attacked edge. The battle is
left to end by itself (all troops down or the timer), then Return Home, or surrender once the
damage % stops growing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace

from cob.attack.cards import observe, with_unit_kinds
from cob.attack.collectors import read_collectors
from cob.attack.damage import damage_reader, read_damage
from cob.attack.geometry import (
    EDGES,
    BorderConfig,
    DeployConfig,
    deploy_sides,
    draw_base,
    find_base,
    nearest_edge,
    red_mask,
    spell_points,
)
from cob.attack.loot import LootReader
from cob.attack.troops import SINGLE, SPELL, TROOP, Card, health_low, is_used, read_bar, signature
from cob.core.snapshots import save_snapshot
from cob.screens.navigator import HOME, Navigator
from cob.tasks.deploy import PointMemory, capture_bar, count_change, place_unit, spread, tap_card
from cob.vision.agree import read_stable
from cob.vision.frame import Frame
from cob.vision.match import match

log = logging.getLogger(__name__)

ATTACK_SEARCH, BATTLE, BATTLE_END = "ATTACK_SEARCH", "BATTLE", "BATTLE_END"
SURRENDER_CONFIRM = "SURRENDER_CONFIRM"
# Battle can be cut off by these; waiting for BATTLE_END would only run into the timeout.
INTERRUPTS = frozenset({"POPUP_RELOAD", "POPUP_OTHER_DEVICE"})

DONE = "done"  # battle ended, back home
FAILED = "failed"
COLLECTOR_WORTH = {"full": 2.0, "half": 1.0, "low": 0.0}  # #23: how much a collector pulls the attack
SKIPPED = "skipped"  # base not usable (no outline), still on the scout screen: the caller may press Next


@dataclass(frozen=True)
class AttackConfig:
    max_taps_per_troop: int = 400  # ceiling per troop card; rounds stop earlier once the count stops changing
    check_every: int = 6  # re-check a troop card after this many taps
    ability_delay_s: float = 8.0  # hero abilities this long after the last single unit; 0 = no timer
    ability_low_health: bool = False  # #33: also as soon as a hero's health bar leaves green
    spell_delay_s: float = 8.0  # troops need a moment to reach the buildings the spells land on
    battle_timeout_s: float = 240.0  # 3 min battle + end screen
    tap_pause_s: float = 0.05
    stall_s: float = 15.0  # damage % unchanged this long after full deploy -> surrender
    first_damage_s: float = 45.0  # #78: troops dropped far out can walk this long before the first hit
    watch_poll_s: float = 3.0
    loot_stall_s: float = 0.0  # #114: Available Loot unchanged this long after full deploy -> end; 0 = off
    end_at_damage: int = 0  # #114: end the battle once damage reaches this %; 0 = off
    sides: int = 1  # #44: deploy along this many adjacent edges (1 or 2)
    near_collectors: bool = False  # #23: attack the edge nearest the elixir collectors with loot in them
    cast_spells: bool = True  # cast every spell card inside the attacked edge after the troops
    spell_depth: float = 0.3  # how far towards the base centre spells land (share of the distance)
    max_spell_taps: int = 15  # per spell card (counts are small: x5 is a full spell army)
    spell_pause_s: float = 0.3  # after each cast, before the card check
    spell_misses: int = 3  # spots in a row that cast nothing before a spell card is given up
    leftover_rounds: int = 4  # #19: times per battle that cards still ready in the bar are deployed
    away_s: float = 30.0  # #36: another screen this long during the watch (army window, other app) ends it
    border_looks: int = 6  # frames tried for the red line before the base is skipped
    border_pause_s: float = 0.6  # between those frames


class _BarRead:
    """Bar reads agree when kinds and rough positions match (exact x may jitter a few px)."""

    def __init__(self, cards: list[Card]):
        self.cards = cards
        self.sig = signature(cards)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _BarRead) and self.sig == other.sig

    __hash__ = None


def moved(cards: list[Card], dx: int) -> list[Card]:
    return [replace(c, x0=c.x0 + dx, x1=c.x1 + dx) for c in cards]


@dataclass
class AttackOutcome:
    status: str
    edge: str = ""
    points: int = 0
    deployed: dict[str, int] = field(default_factory=dict)  # kind -> cards deployed
    taps: int = 0
    reason: str = ""
    ended_by: str = ""  # "battle_end" (base destroyed / troops down / timer) or "surrender"
    damage: float = 0.0  # last Overall Damage % read before the battle ended


class AttackTask:
    def __init__(self, nav: Navigator, border: BorderConfig, deploy: DeployConfig, bar: dict,
                 damage: dict, cfg: AttackConfig | None = None, loot: LootReader | None = None,
                 cards=None):
        self.nav = nav
        self.device = nav.device
        self.border = border
        self.deploy = deploy
        self.bar = bar
        self.damage = damage
        self.percent = damage_reader(nav.store, damage)
        self.cfg = cfg or AttackConfig()
        self.loot = loot  # Available Loot rows, for the loot stall (#114)
        self._points: list | None = None  # deploy spots of the current battle
        self._targets: list | None = None  # its spell spots; None = no unit placed, leave leftovers alone
        self._pending: list[Card] = []  # deployed heroes whose ability is not used yet
        self._abilities_at: float | None = None  # when the ability timer runs out
        self.cards = cards  # CardLibrary: names the bar's cards and saves unknown ones for labelling

    def run(self) -> AttackOutcome:
        out = self._attack()
        if out.status in (FAILED, SKIPPED) and self.nav.stop.is_set():
            # Stop cuts reads short (bar, red line, battle watch): that is not a failure to report
            # (live 11-10: "troop bar not readable" a second after Stop).
            out.status, out.reason = FAILED, "stopped"
        log.info("attack %s: edge %s, %d points, %d taps, deployed %s, ended by %s at ~%.0f%%%s",
                 out.status, out.edge, out.points, out.taps, out.deployed, out.ended_by or "-", out.damage,
                 f" ({out.reason})" if out.reason else "")
        if out.status == FAILED:
            if out.reason != "stopped":
                self._report(out)
            self.nav.go_home()
        elif out.status == SKIPPED:
            self._report(out)  # the search goes on from this screen: no going home
        return out

    def _report(self, out: AttackOutcome) -> None:
        """#170: failure report with the screen now and the base frame the attack worked from."""
        images = {}
        base_frame = getattr(self, "_base_frame", None)
        if base_frame is not None:
            try:
                images["base"] = draw_base(base_frame, self.border, self.deploy,
                                           getattr(self, "_points", None))
            except Exception as exc:  # the report must never break the attack
                log.debug("base drawing failed: %s", exc)
            images["base_raw"] = base_frame  # the drawing paints the red mask over the frame
        details = {"reason": out.reason, "edge": out.edge, "points": out.points, "taps": out.taps,
                   "deployed": out.deployed, "ended_by": out.ended_by, "damage": out.damage}
        save_snapshot(self.device.capture(), f"attack_failed_{out.reason[:30]}", details=details,
                      images=images, device=self.device)

    def _attack(self) -> AttackOutcome:
        self._base_frame, self._points, self._targets = None, None, None
        self._pending, self._abilities_at = [], None
        got = self.nav.wait_for({ATTACK_SEARCH, BATTLE}, 10)
        if got is None:
            return AttackOutcome(FAILED, reason="not on the search/battle screen")
        self._base_frame = got[1].bgr
        # The battle camera starts zoomed in whatever the village zoom; zoomed in, part of the red
        # deploy line is off screen or under the bar and deploy points land inside the base.
        self.nav.zoom_out()
        bar = read_stable(lambda: Frame(self.device.capture()), self._read_bar, need=2, max_frames=8,
                          stop=self.nav.stop)
        if bar is None:
            return AttackOutcome(FAILED, reason="troop bar not readable")
        cards = bar.cards
        frame, base = self._find_base()
        if base is None:
            return self._no_outline()
        self._red = red_mask(frame.bgr, self.border, base)  # every point checked against the real red line
        edge, points = self._choose_side(frame, base)
        self._points = points
        if len(points) < 3:
            return AttackOutcome(FAILED, edge=edge, points=len(points), reason="no room to deploy")

        out = AttackOutcome(DONE, edge=edge, points=len(points))
        names = observe(self.cards, frame.bgr, cards) if self.cards is not None else [None] * len(cards)
        cards = with_unit_kinds(self.cards, cards, names)  # a recognised unit knows its own kind
        log.info("bar: %s", ", ".join(f"{n or c.kind}@{c.center[0]}"
                                      for c, n in zip(cards, names, strict=True)))
        wide = None  # same edge further out, for units the near points refused
        for card in [c for c in cards if c.kind == TROOP and not c.used]:
            taps, ok = self._deploy_troop(card, points)
            if not ok:
                wide = wide or self._wide_points(base, edge)
                if wide:
                    log.info("troop card@%d: not confirmed empty; trying points further out", card.x0)
                    more, ok = self._deploy_troop(card, wide)
                    taps += more
            if not ok and not out.deployed:
                # Nothing placed yet: the outline is probably off on this side (live 12-03: a whole
                # edge lay inside the base, no unit was placed and the spells were wasted).
                for other, spots in self._other_edges(base, edge):
                    log.info("troop card@%d: edge %s refused; trying %s", card.x0, edge, other)
                    more, ok = self._deploy_troop(card, spots)
                    taps += more
                    if ok:
                        edge, points, wide = other, spots, None
                        out.edge, out.points, self._points = edge, len(points), points
                        break
            out.taps += taps
            if ok:
                out.deployed[TROOP] = out.deployed.get(TROOP, 0) + 1
            else:
                log.warning("troop card@%d: deployment could not be confirmed", card.x0)
        singles = [c for c in cards if c.kind == SINGLE and not c.used]
        placed = []
        memory = PointMemory()  # points the game took / refused, shared by the single units
        for card in singles:
            ok = place_unit(self.nav, card, points, memory=memory)
            if not ok:
                wide = wide or self._wide_points(base, edge)
                ok = place_unit(self.nav, card, wide, select=False, memory=memory) if wide else False
            if ok:
                placed.append(card)
            else:
                log.warning("single card@%d could not be placed", card.x0)
        out.taps += 2 * len(singles)
        singles = placed
        out.deployed[SINGLE] = len(singles)
        out.deployed[SPELL] = 0
        spells = [c for c in cards if c.kind == SPELL and not c.used] if self.cfg.cast_spells else []
        if not singles and not out.deployed.get(TROOP):
            log.warning("no unit placed; keeping the spells")
            spells = []
        delay = self.cfg.ability_delay_s
        self._pending = list(singles)  # includes siege / clan castle, where the tap is harmless
        self._abilities_at = self.nav.now() + delay if delay > 0 else None
        if singles or spells:
            hold = self.cfg.spell_delay_s if spells else 0.0
            if singles and not self.cfg.ability_low_health:
                hold = max(hold, delay)
            out.taps += self._hold(hold)
            shift = self._bar_shift(spells)
            self._pending, spells = moved(self._pending, shift), moved(spells, shift)
            out.taps += self._use_abilities()
        targets = spell_points(base, points, self.border.ui, self.cfg.spell_depth)
        if singles or out.deployed.get(TROOP):
            self._targets = targets
        if spells:
            for card in spells:
                taps, ok = self._cast_spell(card, targets)
                out.taps += taps
                if ok:
                    out.deployed[SPELL] += 1
                else:
                    log.warning("spell card@%d: casting could not be confirmed", card.x0)
        end = self._watch_battle(out)
        if end is None:
            out.status, out.reason = FAILED, "stopped" if self.nav.stop.is_set() else "battle did not end"
            return out
        if end in INTERRUPTS:
            out.status, out.reason = FAILED, f"battle interrupted ({end})"
            return out
        if not self.nav.go_home().ok:
            out.status, out.reason = FAILED, "could not return home"
        elif end not in (BATTLE_END, HOME):  # left the battle on another screen: result unknown
            out.status, out.reason = FAILED, f"battle left on {end}"
        return out

    def _watch_battle(self, out: AttackOutcome) -> str | None:
        """Until BATTLE_END or an interrupting popup: surrender once the damage % stops growing.

        #135: after a 3-star win the results screen went unrecognised and the village showed up later, so
        HOME also ends the watch, and the first other screen after 100 % is saved for a template."""
        start = self.nav.now()
        best, changed_at = -1, start
        loot, loot_at = None, start
        surrendered = stalled = shot = False
        rounds = self.cfg.leftover_rounds
        last, away_since = None, None
        while not self.nav.stop.is_set() and self.nav.now() - start <= self.cfg.battle_timeout_s:
            cls, frame = self.nav.classify()
            if cls.screen != last:
                log.debug("battle watch: %s", cls.screen)
                last = cls.screen
            if cls.screen == BATTLE_END or cls.screen in INTERRUPTS:
                out.ended_by = out.ended_by or "battle_end"
                return cls.screen
            if cls.screen == HOME:
                out.ended_by = out.ended_by or "home"
                return cls.screen
            now = self.nav.now()
            # #36: live, the watch sat 3-4 min on the army window / another app until its timeout.
            if cls.screen in (BATTLE, SURRENDER_CONFIRM):
                away_since = None
            elif away_since is None:
                away_since = now
            elif now - away_since >= self.cfg.away_s:
                log.info("battle watch: %s for %.0f s; the battle is not on screen any more", cls.screen,
                         now - away_since)
                out.ended_by = out.ended_by or f"left battle ({cls.screen})"
                return cls.screen
            if best >= 100 and cls.screen != BATTLE and not shot:
                save_snapshot(frame.bgr, f"after_100pct_{cls.screen.lower()}", device=self.device)
                shot = True
            if cls.screen == SURRENDER_CONFIRM:
                self._tap_template(frame, "okay_button")
            elif cls.screen == BATTLE and not surrendered:
                out.taps += self._use_abilities(frame.bgr)
                if rounds > 0 and self._deploy_leftovers(frame, out):
                    rounds -= 1
                    changed_at = loot_at = self.nav.now()  # new units: give them time to do damage
                pct = read_damage(self.percent, frame, self.damage)
                grew = pct is not None and pct > best
                if grew:
                    best, changed_at = pct, now
                    out.damage = float(pct)
                    log.debug("damage %d%%", pct)
                now_loot = self.loot.read(frame) if self.cfg.loot_stall_s > 0 and self.loot else None
                if now_loot is not None and now_loot != loot:
                    loot, loot_at = now_loot, now
                why = label = None
                if not grew and ((best > 0 and now - changed_at >= self.cfg.stall_s) or (
                        best <= 0 and now - start >= self.cfg.first_damage_s)):
                    why = f"damage stalled at {out.damage:.0f}% for {now - changed_at:.0f} s"
                    label = f"stall_surrender_{out.damage:.0f}pct"
                elif self.cfg.end_at_damage > 0 and best >= self.cfg.end_at_damage:
                    why = f"damage reached {best}% (end at {self.cfg.end_at_damage}%)"
                    label = f"end_at_damage_{best}pct"
                elif loot is not None and now - loot_at >= self.cfg.loot_stall_s:
                    why = f"no new loot for {now - loot_at:.0f} s at {out.damage:.0f}%"
                    label = f"loot_stall_{out.damage:.0f}pct"
                if why:
                    if not stalled:  # once: a missed button is retried every poll
                        log.info("%s; surrendering", why)
                        save_snapshot(frame.bgr, label, device=self.device)
                        stalled = True
                    if self._surrender(frame):
                        surrendered, out.ended_by = True, "surrender"
                        continue
            # A hero can go from green to defeated in ~10 s: look more often while one still has its ability.
            fast = self.cfg.ability_low_health and self._pending
            self.nav.sleep(min(0.3, self.cfg.watch_poll_s) if fast else self.cfg.watch_poll_s)
        return None

    def _surrender(self, frame: Frame) -> bool:
        """The red button says Surrender until the first star, End Battle after it (#78). Then the
        confirm dialog's Okay; a dialog the classifier does not know still has its Okay there."""
        if not (self._tap_template(frame, "surrender_button") or self._tap_template(frame, "end_battle")):
            return False
        got = self.nav.wait_for({SURRENDER_CONFIRM, BATTLE_END}, 6)
        if got is None:
            self._tap_template(self.nav.classify()[1], "okay_button")
        elif got[0].screen == SURRENDER_CONFIRM:
            self._tap_template(got[1], "okay_button")
        return True

    def _tap_template(self, frame: Frame, name: str) -> bool:
        hit = match(frame, self.nav.store.get(name))
        if hit is None:
            return False
        self.nav.tap_match(hit)
        return True

    def _tap_card(self, card: Card) -> None:
        """Somewhere on the card's picture (above the level badge, below the count)."""
        tap_card(self.nav, card)

    def _no_outline(self) -> AttackOutcome:
        """No usable outline: while the base is still being scouted it can be skipped with Next instead
        of ending the search (the caller decides); once the battle is on, the attack failed."""
        scouting = self.nav.classify()[0].screen == ATTACK_SEARCH
        return AttackOutcome(SKIPPED if scouting else FAILED, reason="base border not found or unclear")

    def _find_base(self) -> tuple[Frame, object]:
        """The base outline from the red no-deploy line. The line pulses and fades in after the camera
        moves (live: 3 of 3 failed attacks had no red pixel at all in the frame looked at, the line was
        there a moment later), so a frame without an outline is followed by a few more."""
        for look in range(max(1, self.cfg.border_looks)):
            if look:
                self.nav.sleep(self.cfg.border_pause_s)
                if self.nav.stop.is_set():
                    break
            frame = Frame(self.device.capture())
            self._base_frame = frame.bgr
            base = find_base(frame.bgr, self.border)
            if base is not None:
                if look:
                    log.info("base outline found on look %d (the red line was not showing before)", look + 1)
                return frame, base
        log.info("no base outline in %d looks", look + 1)
        return frame, None

    def _read_bar(self, frame: Frame) -> _BarRead | None:
        cards = read_bar(frame.bgr, self.bar)
        if not any(c.kind in (TROOP, SINGLE) for c in cards):
            return None
        return _BarRead(cards)

    def _choose_side(self, frame: Frame, base) -> tuple[str, list]:
        """(edge, deploy points): the edge with the most room, or with near_collectors (#23) the one next
        to the collectors worth raiding, unless that edge has less than half the room."""
        edge, points = deploy_sides(base, self.deploy, self.border.ui, self.cfg.sides, red=self._red)
        if not self.cfg.near_collectors:
            return edge, points
        found = read_collectors(frame, self.nav.store)
        near = None
        if found.full + found.half >= 2:  # a single one says little about the base
            near = nearest_edge(base, [(x, y, COLLECTOR_WORTH[look]) for x, y, look in found.spots])
        if near is None:
            log.info("collectors %s: no side to prefer, %s has the most room", found, edge)
            return edge, points
        side, spots = deploy_sides(base, replace(self.deploy, edge=near), self.border.ui, self.cfg.sides,
                                   red=self._red)
        if len(spots) < max(3, len(points) / 2):
            log.info("collectors %s are near %s, which has no room; using %s", found, near, edge)
            return edge, points
        log.info("collectors %s: attacking %s, the side nearest to them", found, side)
        return side, spots

    def _wide_points(self, base, edge: str) -> list:
        wide = replace(self.deploy, edge=edge.split("+")[0], margin=self.deploy.margin * 3)
        return deploy_sides(base, wide, self.border.ui, self.cfg.sides, red=getattr(self, "_red", None))[1]

    def _hold(self, seconds: float) -> int:
        """Wait; with low-health abilities on, watch the heroes meanwhile. Returns the taps made."""
        if not (self.cfg.ability_low_health and self._pending):
            self.nav.sleep(seconds)
            return 0
        taps, end = 0, self.nav.now() + seconds
        while self.nav.now() < end and not self.nav.stop.is_set():
            taps += self._use_abilities(capture_bar(self.device))
            self.nav.sleep(0.3)
        return taps

    def _use_abilities(self, bgr=None) -> int:
        """#33: use the abilities that are due: all once the timer ran out, else (from `bgr`) those of
        heroes whose health bar left green. Returns the number of taps."""
        due = self._abilities_at is not None and self.nav.now() >= self._abilities_at
        taps, waiting = 0, []
        for card in self._pending:
            watched = not due and bgr is not None and self.cfg.ability_low_health
            if due or (watched and health_low(bgr, card)):
                if not due:
                    log.info("hero card@%d: health is low; using the ability", card.x0)
                self._tap_card(card)
                self._pause()
                taps += 1
            elif not (watched and is_used(bgr, card, self.bar)):  # grey: used already or defeated
                waiting.append(card)
        self._pending = waiting
        return taps

    def _other_edges(self, base, edge: str) -> list[tuple[str, list]]:
        """The edges not used yet that have room to deploy, most points first."""
        red = getattr(self, "_red", None)
        found = [deploy_sides(base, replace(self.deploy, edge=e), self.border.ui, red=red)
                 for e in EDGES if e not in edge.split("+")]
        return sorted((f for f in found if len(f[1]) >= 3), key=lambda f: -len(f[1]))

    def _bar_shift(self, spells: list[Card]) -> int:
        """How far the bar moved since it was read. A bonus troop card can join on the left mid-battle
        and push every other card one slot right (live 12-15: the old places hit the wrong cards, so one
        spell was never cast). Measured on the spells, which are all still in the bar."""
        if not spells:
            return 0
        now = [c for c in read_bar(self.device.capture(), self.bar) if c.kind == SPELL and not c.used]
        shifts = [b.x0 - a.x0 for a, b in zip(spells, now, strict=False)]
        if len(now) != len(spells) or max(shifts) - min(shifts) > 10 or abs(shifts[0]) < 40:
            return 0
        log.info("troop bar moved %+d px since it was read", shifts[0])
        return shifts[0]

    def _deploy_leftovers(self, frame: Frame, out: AttackOutcome) -> bool:
        """#19: deploy troops and cast spells that are still ready in the bar during the battle: bonus
        troops that joined later, and cards a refused tap left behind. False when there are none."""
        if self._targets is None:
            return False
        kinds = (TROOP, SPELL) if self.cfg.cast_spells else (TROOP,)
        left = [c for c in read_bar(frame.bgr, self.bar) if c.kind in kinds and not c.used]
        for card in left:
            deploy = self._deploy_troop if card.kind == TROOP else self._cast_spell
            taps, ok = deploy(card, self._points if card.kind == TROOP else self._targets)
            out.taps += taps
            if ok:
                out.deployed[card.kind] = out.deployed.get(card.kind, 0) + 1
            log.info("%s card@%d still in the bar: %s", card.kind, card.x0,
                     "deployed" if ok else "could not be deployed")
        return bool(left)

    def _deploy_troop(self, card: Card, points: list) -> tuple[int, bool]:
        """Tap until the card greys out; return False if emptying it cannot be confirmed.

        Rounds of `check_every` taps go on while each round changes the card's count, so a big stack
        (150 barbarians) is placed in full; a round that changes nothing means these points are
        refused (inside the red line / blocked) and the caller tries points further out (#98)."""
        taps = 0
        self._tap_card(card)
        self._pause()
        last = capture_bar(self.device)
        while taps < self.cfg.max_taps_per_troop and not self.nav.stop.is_set():
            if self.nav.stop.is_set():
                return taps, False
            n = min(self.cfg.check_every, self.cfg.max_taps_per_troop - taps)
            round_points = [self.nav.human.near(*points[(taps + i) % len(points)]) for i in range(n)]
            batch = getattr(self.device, "tap_many", None)
            if batch is not None:  # #166: one adb call per round (Wi-Fi: ~0.45 s per call)
                batch(round_points)
            else:
                for p in round_points:
                    self.device.tap(*p)
                    self._pause()
            taps += n
            now = capture_bar(self.device)
            if is_used(now, card, self.bar):
                return taps, True
            if count_change(last, now, card) < 3.0:
                return taps, False
            last = now
        return taps, False

    def _cast_spell(self, card: Card, targets: list) -> tuple[int, bool]:
        """One cast per tap, checked each time, until the card greys out. One at a time because a card
        that runs out hands the selection to the next card, and a blind extra tap would cast that."""
        if not targets:
            return 0, False
        self._tap_card(card)
        self._pause()
        last = capture_bar(self.device)
        order = spread(targets, len(targets) // 2, len(targets))  # different spots, middle first
        taps = misses = 0
        while taps < self.cfg.max_spell_taps and not self.nav.stop.is_set():
            self.device.tap(*self.nav.human.near(*order[taps % len(order)]))
            taps += 1
            self.nav.sleep(self.cfg.spell_pause_s)
            now = capture_bar(self.device)
            if is_used(now, card, self.bar):
                return taps, True
            if self._use_abilities(now):
                self._tap_card(card)  # the hero card took the selection: pick the spell again
                self._pause()
            # A tap that cast nothing (a UI box, a spot the game refused): try other spots, not for ever.
            misses = misses + 1 if count_change(last, now, card) < 3.0 else 0
            if misses >= self.cfg.spell_misses:
                return taps, False
            last = now
        return taps, False

    def _pause(self) -> None:
        self.nav.sleep(self.cfg.tap_pause_s)
