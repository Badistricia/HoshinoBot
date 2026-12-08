# -*- coding: utf-8 -*-
"""Full lifeRestart rule engine with condition evaluator, talents, branches, judgements & achievements."""
from __future__ import annotations

import json
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

MAX_SINGLE_STAT = 10
TOTAL_STAT_POINTS = 20
MAX_SIM_AGE = 500
DEFAULT_THEME = "default"
CROSSOVER_TALENT_WEIGHT = 2.4

DATA_ROOT = Path(__file__).resolve().parent / "data"

STAT_META: List[Tuple[str, str]] = [
    ("CHR", "颜值"),
    ("INT", "智力"),
    ("STR", "体质"),
    ("MNY", "家境"),
    ("SPR", "快乐"),
]

GRADE_LABELS: Dict[int, str] = {
    0: "普通",
    1: "稀有",
    2: "史诗",
    3: "传说",
}

INITIAL_TALENT_GRADE_WEIGHTS: Dict[int, int] = {
    0: 75,
    1: 25,
}

RANK_TALENT_GRADE_WEIGHTS: Dict[str, Dict[int, int]] = {
    "D": {0: 85, 1: 15},
    "C": {0: 65, 1: 35},
    "B": {0: 42, 1: 35, 2: 18, 3: 5},
    "A": {0: 22, 1: 35, 2: 31, 3: 12},
    "S": {0: 10, 1: 25, 2: 41, 3: 24},
    "SSR": {0: 5, 1: 15, 2: 40, 3: 40},
}

_HIGHLIGHT_KEYWORDS = (
    "修仙", "渡劫", "元婴", "金丹", "筑基", "飞升", "灵根", "仙", "盒",
    "结婚", "高考", "清华", "北大", "首富", "诺贝尔", "中奖", "外星",
    "穿越", "重生", "总统", "世界冠军", "亿", "奇迹", "神",
)


@dataclass
class TalentItem:
    id: int
    name: str
    description: str
    grade: int
    grade_label: str
    triggered: bool = False
    source: str = ""


@dataclass
class StatEvaluation:
    key: str
    label: str
    base: int
    final: int
    judge: str
    grade: int
    pct: int


@dataclass
class AchievementItem:
    id: int
    name: str
    description: str
    grade: int
    grade_label: str


@dataclass
class TimelineNode:
    age: int
    text: str
    tag: str = ""
    style: str = "normal"  # normal | rare | branch | talent | bad | ending
    score: float = 0.0
    order: int = 0


@dataclass
class LifeSummary:
    player_name: str
    theme: str
    is_custom_stats: bool
    final_age: int
    age_judge: str
    age_grade: int
    sum_score: int
    sum_judge: str
    sum_grade: int
    rank: str
    talents: List[TalentItem]
    stat_rows: List[StatEvaluation]
    achievements: List[AchievementItem]
    total_achievements: int
    events: List[TimelineNode]
    total_events_count: int
    epitaph: str
    base_stats: Dict[str, int] = field(default_factory=dict)
    final_stats: Dict[str, int] = field(default_factory=dict)
    all_achievement_ids: List[int] = field(default_factory=list)


class ThemeDataset:
    """Cached dataset loaded from data/<theme>/."""

    def __init__(self, theme_dir: Path) -> None:
        self.theme_dir = theme_dir
        self.age_raw: Dict[str, Any] = json.loads((theme_dir / "age.json").read_text(encoding="utf-8"))
        self.events_raw: Dict[str, Any] = json.loads((theme_dir / "events.json").read_text(encoding="utf-8"))
        self.talents_raw: Dict[str, Any] = json.loads((theme_dir / "talents.json").read_text(encoding="utf-8"))
        self.achievements_raw: Dict[str, Any] = json.loads((theme_dir / "achievement.json").read_text(encoding="utf-8"))
        self.judgement_raw: Dict[str, List[Dict[str, Any]]] = json.loads(
            (theme_dir / "judgement.json").read_text(encoding="utf-8")
        )

        # Normalize events keyed by int id
        self.events: Dict[int, Dict[str, Any]] = {}
        for k, v in self.events_raw.items():
            try:
                eid = int(v.get("id", k))
            except (TypeError, ValueError):
                continue
            self.events[eid] = v

        # Normalize talents keyed by int id
        self.talents: Dict[int, Dict[str, Any]] = {}
        self.talents_by_grade: Dict[int, List[int]] = {0: [], 1: [], 2: [], 3: []}
        self._merge_talents(self.talents_raw)

        # Normalize age pools: age -> list[(event_id, weight)]
        self.age_events: Dict[int, List[Tuple[int, float]]] = {}
        for k, v in self.age_raw.items():
            try:
                age_num = int(v.get("age", k))
            except (TypeError, ValueError):
                continue
            pool: List[Tuple[int, float]] = []
            for entry in v.get("event", []):
                parsed = self._parse_age_event_entry(entry)
                if parsed is not None:
                    pool.append(parsed)
            self.age_events[age_num] = pool

        # Normalize achievements
        self.achievements: List[Dict[str, Any]] = []
        self._achievements_index: Dict[int, int] = {}
        self._merge_achievements(self.achievements_raw)

        # Load hot-pluggable expansion packs from data/<theme>/packs/*.json
        self._load_packs()

        # Precompute high/low stat condition affinity for each event (zero runtime regex overhead)
        _high_re = re.compile(r"\b(CHR|INT|STR|MNY|SPR)\s*(?:>=|>)")
        _low_re = re.compile(r"\b(CHR|INT|STR|MNY|SPR)\s*(?:<=|<)")
        self.event_stat_affinity: Dict[int, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {}
        for eid, ev in self.events.items():
            inc_str = str(ev.get("include") or "")
            if not inc_str:
                continue
            hi = tuple(dict.fromkeys(_high_re.findall(inc_str)))
            lo = tuple(dict.fromkeys(_low_re.findall(inc_str)))
            if hi or lo:
                self.event_stat_affinity[eid] = (hi, lo)

        # Ensure mutual exclusions are symmetric across base & pack talents
        for tid, t_obj in self.talents.items():
            for other_id in list(t_obj["_exclusive"]):
                other = self.talents.get(other_id)
                if other is not None:
                    other["_exclusive"].add(tid)

    @staticmethod
    def _parse_age_event_entry(entry: Any) -> Optional[Tuple[int, float]]:
        if isinstance(entry, int):
            return (entry, 1.0)
        if isinstance(entry, str):
            parts = entry.split("*")
            try:
                eid = int(parts[0].strip())
                w = 1.0
                for wp in parts[1:]:
                    w *= float(wp.strip())
                return (eid, max(0.0, w))
            except ValueError:
                return None
        return None

    def _merge_talents(self, raw_talents: Any) -> None:
        if isinstance(raw_talents, dict):
            pairs = list(raw_talents.items())
        elif isinstance(raw_talents, list):
            pairs = [(None, v) for v in raw_talents if isinstance(v, dict)]
        else:
            return
        for k, v in pairs:
            if not isinstance(v, dict):
                continue
            try:
                tid = int(v.get("id", k))
            except (TypeError, ValueError):
                continue
            excl: Set[int] = set()
            for raw_excl_key in ("exclusive", "exclude"):
                raw_list = v.get(raw_excl_key)
                if isinstance(raw_list, list):
                    for item in raw_list:
                        try:
                            excl.add(int(item))
                        except (TypeError, ValueError):
                            pass
            item = dict(v)
            item["_id"] = tid
            item["_exclusive"] = excl
            grade = max(0, min(3, int(v.get("grade", 0))))
            item["_grade"] = grade
            item["_source"] = str(v.get("source", "") or "").strip()

            prev = self.talents.get(tid)
            if prev is not None:
                prev_grade = prev["_grade"]
                if tid in self.talents_by_grade[prev_grade]:
                    self.talents_by_grade[prev_grade].remove(tid)

            self.talents[tid] = item
            self.talents_by_grade[grade].append(tid)

    def _merge_events(self, raw_events: Any) -> None:
        if isinstance(raw_events, dict):
            pairs = list(raw_events.items())
        elif isinstance(raw_events, list):
            pairs = [(None, v) for v in raw_events if isinstance(v, dict)]
        else:
            return
        for k, v in pairs:
            if not isinstance(v, dict):
                continue
            try:
                eid = int(v.get("id", k))
            except (TypeError, ValueError):
                continue
            self.events[eid] = v

    def _merge_achievements(self, raw_achievements: Any) -> None:
        if isinstance(raw_achievements, dict):
            pairs = list(raw_achievements.items())
        elif isinstance(raw_achievements, list):
            pairs = [(None, v) for v in raw_achievements if isinstance(v, dict)]
        else:
            return
        for k, v in pairs:
            if not isinstance(v, dict):
                continue
            try:
                aid = int(v.get("id", k))
            except (TypeError, ValueError):
                continue
            item = dict(v)
            item["_id"] = aid
            item["_grade"] = max(0, min(3, int(v.get("grade", 0))))
            if aid in self._achievements_index:
                self.achievements[self._achievements_index[aid]] = item
            else:
                self._achievements_index[aid] = len(self.achievements)
                self.achievements.append(item)

    def _merge_age_inject(self, raw_injects: Any) -> None:
        if not isinstance(raw_injects, list):
            return
        for block in raw_injects:
            if not isinstance(block, dict):
                continue
            ages_spec = block.get("ages")
            events_spec = block.get("events")
            if not isinstance(ages_spec, list) or not isinstance(events_spec, list) or not ages_spec:
                continue
            parsed_events: List[Tuple[int, float]] = []
            for entry in events_spec:
                parsed = self._parse_age_event_entry(entry)
                if parsed is not None:
                    parsed_events.append(parsed)
            if not parsed_events:
                continue
            try:
                if len(ages_spec) == 2:
                    start_age, end_age = int(ages_spec[0]), int(ages_spec[1])
                    if start_age <= end_age:
                        target_ages = list(range(start_age, end_age + 1))
                    else:
                        target_ages = [start_age, end_age]
                else:
                    target_ages = [int(a) for a in ages_spec]
            except (TypeError, ValueError):
                continue
            for age_num in target_ages:
                pool = self.age_events.setdefault(age_num, [])
                pool.extend(parsed_events)

    def _load_packs(self) -> None:
        packs_dir = self.theme_dir / "packs"
        if not packs_dir.is_dir():
            return
        for pack_path in sorted(packs_dir.glob("*.json")):
            try:
                pack_data = json.loads(pack_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(pack_data, dict):
                continue
            if "talents" in pack_data:
                self._merge_talents(pack_data["talents"])
            if "events" in pack_data:
                self._merge_events(pack_data["events"])
            if "age_inject" in pack_data:
                self._merge_age_inject(pack_data["age_inject"])
            if "achievements" in pack_data:
                self._merge_achievements(pack_data["achievements"])


_DATASET_CACHE: Dict[str, ThemeDataset] = {}
_ACHIEVEMENT_CATALOG_CACHE: Dict[str, Dict[int, AchievementItem]] = {}


def load_dataset(theme: str = DEFAULT_THEME) -> ThemeDataset:
    if theme not in _DATASET_CACHE:
        theme_dir = DATA_ROOT / theme
        if not theme_dir.is_dir():
            theme_dir = DATA_ROOT / DEFAULT_THEME
        _DATASET_CACHE[theme] = ThemeDataset(theme_dir)
    return _DATASET_CACHE[theme]


def get_reincarnation_title(ach_count: int) -> Tuple[str, str]:
    """Return (title_text, tier_class) based on cumulative unlocked achievement count."""
    n = max(0, int(ach_count))
    if n < 5:
        return ("初入轮回", "t0")
    if n < 15:
        return ("红尘旅人", "t1")
    if n < 30:
        return ("百世行者", "t2")
    if n < 50:
        return ("因果织梦者", "t3")
    if n < 80:
        return ("逆命真君", "t4")
    return ("诸天大能", "t5")


def get_achievement_catalog(theme: str = DEFAULT_THEME) -> Dict[int, AchievementItem]:
    """Return full {achievement_id: AchievementItem} mapping for the given theme."""
    if theme not in _ACHIEVEMENT_CATALOG_CACHE:
        dataset = load_dataset(theme)
        catalog: Dict[int, AchievementItem] = {}
        for ach in dataset.achievements:
            aid = int(ach["_id"])
            g = int(ach["_grade"])
            catalog[aid] = AchievementItem(
                id=aid,
                name=str(ach.get("name", "")),
                description=str(ach.get("description", "")),
                grade=g,
                grade_label=GRADE_LABELS.get(g, "普通"),
            )
        _ACHIEVEMENT_CATALOG_CACHE[theme] = catalog
    return _ACHIEVEMENT_CATALOG_CACHE[theme]


# ---------------------------------------------------------------------------
# Condition expression evaluator
# ---------------------------------------------------------------------------

_ATOM_RE = re.compile(r"^\s*([A-Z]+)\s*(>=|<=|==|!=|>|<|\?|!)\s*(.+?)\s*$")


def _parse_num_set(raw: str) -> Set[float]:
    s = raw.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    result: Set[float] = set()
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.add(float(part))
        except ValueError:
            continue
    return result


def _eval_atom(atom: str, ctx: Dict[str, Any]) -> bool:
    m = _ATOM_RE.match(atom)
    if not m:
        return False
    var_name, op, rhs = m.group(1), m.group(2), m.group(3)
    if var_name not in ctx:
        return False
    lhs = ctx[var_name]

    if op in ("?", "!"):
        target_set = _parse_num_set(rhs)
        if isinstance(lhs, (set, list, tuple)):
            lhs_nums = {float(x) for x in lhs}
            hit = bool(lhs_nums & target_set)
        else:
            try:
                hit = float(lhs) in target_set
            except (TypeError, ValueError):
                return False
        return hit if op == "?" else (not hit)

    try:
        lhs_val = float(lhs)
        rhs_val = float(rhs)
    except (TypeError, ValueError):
        return False

    if op == ">":
        return lhs_val > rhs_val
    if op == "<":
        return lhs_val < rhs_val
    if op == ">=":
        return lhs_val >= rhs_val
    if op == "<=":
        return lhs_val <= rhs_val
    if op == "==":
        return lhs_val == rhs_val
    if op == "!=":
        return lhs_val != rhs_val
    return False


def _split_top_level(expr: str, sep: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    bracket = 0
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket -= 1
        elif ch == sep and depth == 0 and bracket == 0:
            parts.append(expr[start:idx])
            start = idx + 1
    parts.append(expr[start:])
    return parts


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        wraps_all = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def check_condition(expr: Optional[str], ctx: Dict[str, Any]) -> bool:
    """Safely evaluate a lifeRestart condition expression."""
    if not expr or not isinstance(expr, str):
        return True
    try:
        s = _strip_outer_parens(expr)
        if not s:
            return True

        or_parts = _split_top_level(s, "|")
        if len(or_parts) > 1:
            return any(check_condition(p, ctx) for p in or_parts)

        and_parts = _split_top_level(s, "&")
        if len(and_parts) > 1:
            return all(check_condition(p, ctx) for p in and_parts)

        return _eval_atom(s, ctx)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Helpers: stats, talents, judgements, timeline selection
# ---------------------------------------------------------------------------

def _random_initial_stats(rng: random.Random) -> Tuple[int, int, int, int]:
    """Randomly allocate TOTAL_STAT_POINTS across 4 stats, each in 0..MAX_SINGLE_STAT."""
    stats = [0, 0, 0, 0]
    remain = TOTAL_STAT_POINTS
    while remain > 0:
        candidates = [i for i, v in enumerate(stats) if v < MAX_SINGLE_STAT]
        idx = rng.choice(candidates)
        stats[idx] += 1
        remain -= 1
    return (stats[0], stats[1], stats[2], stats[3])


def _draw_talents_weighted(
    dataset: ThemeDataset,
    rng: random.Random,
    grade_weights_map: Dict[int, int],
    count: int = 3,
    exclude_ids: Optional[Set[int]] = None,
    avoid_mutual_exclusion: bool = True,
) -> List[Dict[str, Any]]:
    """Draw `count` talents strictly within the allowed grades of `grade_weights_map`."""
    allowed_grades = [g for g, w in grade_weights_map.items() if w > 0 and dataset.talents_by_grade.get(g)]
    grade_weights = [(g, grade_weights_map[g]) for g in allowed_grades]
    chosen: List[Dict[str, Any]] = []
    chosen_ids: Set[int] = set()
    skip_ids: Set[int] = set(exclude_ids or ())
    blocked_ids: Set[int] = set()

    attempts = 0
    while len(chosen) < count and attempts < 300 and grade_weights:
        attempts += 1
        grades = [g for g, _ in grade_weights]
        weights = [w for _, w in grade_weights]
        picked_grade = rng.choices(grades, weights=weights, k=1)[0]
        pool = [
            tid for tid in dataset.talents_by_grade[picked_grade]
            if tid not in chosen_ids and tid not in skip_ids and (not avoid_mutual_exclusion or tid not in blocked_ids)
        ]
        if not pool:
            continue
        pool_weights = [
            CROSSOVER_TALENT_WEIGHT if dataset.talents[tid].get("_source") else 1.0
            for tid in pool
        ]
        tid = rng.choices(pool, weights=pool_weights, k=1)[0]
        t_obj = dataset.talents[tid]
        if avoid_mutual_exclusion and (t_obj["_exclusive"] & chosen_ids):
            continue
        chosen.append(t_obj)
        chosen_ids.add(tid)
        if avoid_mutual_exclusion:
            blocked_ids.update(t_obj["_exclusive"])

    # Fallback within allowed grades only (first respecting mutual exclusion, then relaxing it)
    for enforce_excl in ((True, False) if avoid_mutual_exclusion else (False,)):
        if len(chosen) >= count:
            break
        for g in allowed_grades:
            if len(chosen) >= count:
                break
            cands = list(dataset.talents_by_grade.get(g, []))
            rng.shuffle(cands)
            for tid in cands:
                if len(chosen) >= count:
                    break
                if tid in chosen_ids or tid in skip_ids:
                    continue
                t_obj = dataset.talents[tid]
                if enforce_excl and (tid in blocked_ids or (t_obj["_exclusive"] & chosen_ids)):
                    continue
                chosen.append(t_obj)
                chosen_ids.add(tid)
                if enforce_excl:
                    blocked_ids.update(t_obj["_exclusive"])

    return chosen


def roll_initial_talents(theme: str = DEFAULT_THEME, seed: Optional[int] = None) -> List[int]:
    """Roll 3 non-mutually-exclusive initial talents (grade 0: 75%, grade 1: 25%)."""
    dataset = load_dataset(theme)
    rng = random.Random(seed)
    chosen = _draw_talents_weighted(
        dataset,
        rng,
        INITIAL_TALENT_GRADE_WEIGHTS,
        count=3,
        avoid_mutual_exclusion=True,
    )
    return [t["_id"] for t in chosen]


def roll_candidate_talents(
    rank: str,
    current_talent_ids: Sequence[int],
    count: int = 3,
    theme: str = DEFAULT_THEME,
    seed: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Roll `count` new candidate talents based on run rank, distinct from `current_talent_ids`."""
    dataset = load_dataset(theme)
    rng = random.Random(seed)
    weights_map = RANK_TALENT_GRADE_WEIGHTS.get(str(rank).upper(), RANK_TALENT_GRADE_WEIGHTS["D"])
    exclude_set = {int(tid) for tid in current_talent_ids}
    chosen = _draw_talents_weighted(
        dataset,
        rng,
        weights_map,
        count=count,
        exclude_ids=exclude_set,
        avoid_mutual_exclusion=True,
    )
    return [
        {
            "id": t["_id"],
            "name": str(t.get("name", "")),
            "description": str(t.get("description", "")),
            "grade": t["_grade"],
            "grade_label": GRADE_LABELS.get(t["_grade"], "普通"),
            "source": t.get("_source", ""),
        }
        for t in chosen
    ]


def check_talent_conflicts(
    talent_ids: Sequence[int],
    theme: str = DEFAULT_THEME,
) -> Optional[Tuple[str, str]]:
    """Check if any pair in `talent_ids` is mutually exclusive. Returns (name_a, name_b) or None."""
    dataset = load_dataset(theme)
    ids = [int(tid) for tid in talent_ids]
    for i in range(len(ids)):
        ta = dataset.talents.get(ids[i])
        if not ta:
            continue
        for j in range(i + 1, len(ids)):
            tb = dataset.talents.get(ids[j])
            if not tb:
                continue
            if ids[j] in ta["_exclusive"] or ids[i] in tb["_exclusive"]:
                return (str(ta.get("name", ids[i])), str(tb.get("name", ids[j])))
    return None


def get_talent_items(
    talent_ids: Sequence[int],
    theme: str = DEFAULT_THEME,
) -> List[TalentItem]:
    """Resolve talent IDs into TalentItem objects for display."""
    dataset = load_dataset(theme)
    items: List[TalentItem] = []
    for raw_id in talent_ids:
        t = dataset.talents.get(int(raw_id))
        if not t:
            continue
        g = t["_grade"]
        items.append(
            TalentItem(
                id=t["_id"],
                name=str(t.get("name", "")),
                description=str(t.get("description", "")),
                grade=g,
                grade_label=GRADE_LABELS.get(g, "普通"),
                triggered=False,
                source=t.get("_source", ""),
            )
        )
    return items


def _judge_value(dataset: ThemeDataset, stat_key: str, value: int) -> Tuple[str, int]:
    entries = dataset.judgement_raw.get(stat_key, [])
    for entry in reversed(entries):
        min_v = entry.get("min")
        if min_v is None or value >= min_v:
            return str(entry.get("judge", "普通")), int(entry.get("grade", 0))
    return "普通", 0


def _compute_rank(sum_score: int) -> str:
    if sum_score >= 120:
        return "SSR"
    if sum_score >= 110:
        return "S"
    if sum_score >= 100:
        return "A"
    if sum_score >= 80:
        return "B"
    if sum_score >= 60:
        return "C"
    return "D"


def _build_epitaph(
    final_age: int,
    age_judge: str,
    sum_judge: str,
    sum_score: int,
    achievements: Sequence[AchievementItem],
) -> str:
    if final_age >= 100:
        return f"历经 {final_age} 载岁月（{age_judge}），终成「{sum_judge}」之境，留下一段超凡传奇。"
    if achievements:
        top_ach = achievements[0]
        return f"享年 {final_age} 岁（{age_judge}），总评「{sum_judge}」（{sum_score} 分），解锁成就「{top_ach.name}」。"
    if final_age == 0:
        return f"尚未看清这世界便匆匆离场，总评「{sum_judge}」，不如立刻重开！"
    return f"走完 {final_age} 岁人生（{age_judge}），总评「{sum_judge}」（{sum_score} 分），世事如棋，落子无悔。"


def _select_timeline(nodes: List[TimelineNode], min_count: int = 10, max_count: int = 14) -> List[TimelineNode]:
    if not nodes:
        return []

    # Deduplicate repeated identical texts (e.g. 30 consecutive years of "时间跳跃。" or "练气。")
    # Keep at most 1 representative for any repeated middle event, and downweight frequent repeats
    # so highlight slots go to genuinely interesting events.
    if len(nodes) > 2:
        text_counts: Dict[str, int] = {}
        for nd in nodes[1:-1]:
            key = nd.text.strip()
            text_counts[key] = text_counts.get(key, 0) + 1

        first_text = nodes[0].text.strip()
        last_text = nodes[-1].text.strip()

        best_rep_idx: Dict[str, int] = {}
        for idx in range(1, len(nodes) - 1):
            key = nodes[idx].text.strip()
            if not key:
                continue
            prev = best_rep_idx.get(key)
            if prev is None or nodes[idx].score > nodes[prev].score:
                best_rep_idx[key] = idx

        deduped: List[TimelineNode] = [nodes[0]]
        eff_scores: Dict[int, float] = {0: nodes[0].score}
        for idx in range(1, len(nodes) - 1):
            key = nodes[idx].text.strip()
            if key in (first_text, last_text) and text_counts.get(key, 0) >= 2:
                continue
            if best_rep_idx.get(key) != idx:
                continue
            nd = nodes[idx]
            new_pos = len(deduped)
            deduped.append(nd)
            cnt = text_counts.get(key, 1)
            eff_scores[new_pos] = min(nd.score, 1.5) if cnt >= 3 else nd.score

        eff_scores[len(deduped)] = nodes[-1].score
        deduped.append(nodes[-1])
        nodes = deduped
    else:
        eff_scores = {i: nd.score for i, nd in enumerate(nodes)}

    if len(nodes) <= max_count:
        return nodes

    must_indices: Set[int] = {0, len(nodes) - 1}
    selected: Set[int] = set(must_indices)

    middle = [i for i in range(1, len(nodes) - 1)]
    high_priority = [i for i in middle if eff_scores.get(i, nodes[i].score) >= 3.0]
    high_priority.sort(key=lambda i: (-eff_scores.get(i, nodes[i].score), i))

    for i in high_priority:
        if len(selected) >= max_count:
            break
        selected.add(i)

    target = min(max_count, max(min_count, min(12, len(nodes))))
    if len(selected) < target:
        remaining = [i for i in middle if i not in selected]
        need = target - len(selected)
        if remaining and need > 0:
            step = len(remaining) / float(need)
            for k in range(need):
                pos = min(len(remaining) - 1, int(k * step + step / 2.0))
                window = remaining[max(0, pos - 1): min(len(remaining), pos + 2)]
                best_idx = max(window, key=lambda idx: eff_scores.get(idx, nodes[idx].score))
                selected.add(best_idx)

    return [nodes[i] for i in sorted(selected)]


# ---------------------------------------------------------------------------
# Main simulation entry
# ---------------------------------------------------------------------------

def simulate_life(
    player_name: str,
    stats: Optional[Tuple[int, int, int, int]] = None,
    fixed_talent_ids: Optional[Sequence[int]] = None,
    tms: int = 1,
    theme: str = DEFAULT_THEME,
    seed: Optional[int] = None,
) -> LifeSummary:
    dataset = load_dataset(theme)
    rng = random.Random(seed)
    tms_val = max(1, int(tms))

    is_custom = stats is not None
    if stats is None:
        chr_v, int_v, str_v, mny_v = _random_initial_stats(rng)
    else:
        chr_v, int_v, str_v, mny_v = stats

    base_stats = {
        "CHR": chr_v,
        "INT": int_v,
        "STR": str_v,
        "MNY": mny_v,
        "SPR": 5,
    }

    drawn_talents: List[Dict[str, Any]] = []
    if fixed_talent_ids is not None:
        valid_fixed: List[Dict[str, Any]] = []
        seen_fixed: Set[int] = set()
        for raw_tid in fixed_talent_ids:
            try:
                tid = int(raw_tid)
            except (TypeError, ValueError):
                continue
            if tid in seen_fixed or tid not in dataset.talents:
                continue
            seen_fixed.add(tid)
            valid_fixed.append(dataset.talents[tid])
        if len(valid_fixed) == 3:
            drawn_talents = valid_fixed

    if not drawn_talents:
        drawn_talents = _draw_talents_weighted(
            dataset,
            rng,
            INITIAL_TALENT_GRADE_WEIGHTS,
            count=3,
            avoid_mutual_exclusion=True,
        )

    talent_ids: Set[int] = {t["_id"] for t in drawn_talents}
    event_replacements: Dict[int, int] = {}
    for t in drawn_talents:
        rep = t.get("replacement")
        if isinstance(rep, dict):
            ev_rep = rep.get("event")
            if isinstance(ev_rep, dict):
                for src_k, dst_v in ev_rep.items():
                    try:
                        event_replacements[int(src_k)] = int(dst_v)
                    except (TypeError, ValueError):
                        pass

    prop: Dict[str, int] = {
        "CHR": chr_v,
        "INT": int_v,
        "STR": str_v,
        "MNY": mny_v,
        "SPR": 5,
        "LIF": 1,
        "AGE": 0,
    }

    total_status = sum(int(t.get("status", 0)) for t in drawn_talents if t.get("status"))
    four_keys = ["CHR", "INT", "STR", "MNY"]
    if total_status > 0:
        for _ in range(total_status):
            k = rng.choice(four_keys)
            prop[k] += 1
    elif total_status < 0:
        for _ in range(-total_status):
            pos_keys = [k for k in four_keys if prop[k] > 0]
            if not pos_keys:
                break
            prop[rng.choice(pos_keys)] -= 1

    triggered_talents: Set[int] = set()
    for t in drawn_talents:
        if not t.get("condition") and isinstance(t.get("effect"), dict):
            for k, delta in t["effect"].items():
                if k in prop:
                    try:
                        prop[k] += int(delta)
                    except (TypeError, ValueError):
                        pass
            triggered_talents.add(t["_id"])

    # Hook 90032 (死猫): start with STR = 1 and 8 extra lives (9 lives total)
    if 90032 in talent_ids:
        prop["STR"] = 1
        triggered_talents.add(90032)

    cat_lives = 8 if 90032 in talent_ids else 0
    totem_available = 90031 in talent_ids
    mantle_available = 90033 in talent_ids
    last_mantle_phase = 0
    grease_available = 90024 in talent_ids
    stranger_charges = 2 if 90036 in talent_ids else 0
    gros_michel_extinct = False
    cavendish_destroyed = False
    lotto_exploded = False

    high_stats: Dict[str, int] = {
        "HAGE": prop["AGE"],
        "HCHR": prop["CHR"],
        "HINT": prop["INT"],
        "HSTR": prop["STR"],
        "HMNY": prop["MNY"],
        "HSPR": prop["SPR"],
    }
    low_stats: Dict[str, int] = {
        "LCHR": prop["CHR"],
        "LINT": prop["INT"],
        "LSTR": prop["STR"],
        "LMNY": prop["MNY"],
        "LSPR": prop["SPR"],
    }

    triggered_events: Set[int] = set()

    def _update_extremes() -> None:
        if prop["AGE"] > high_stats["HAGE"]:
            high_stats["HAGE"] = prop["AGE"]
        for k in ("CHR", "INT", "STR", "MNY", "SPR"):
            val = prop[k]
            if val > high_stats["H" + k]:
                high_stats["H" + k] = val
            if val < low_stats["L" + k]:
                low_stats["L" + k] = val

    def _compute_sum() -> int:
        return (
            (prop["CHR"] + prop["INT"] + prop["STR"] + prop["MNY"] + prop["SPR"]) * 2
            + math.floor(prop["AGE"] / 2)
        )

    def _make_ctx() -> Dict[str, Any]:
        ctx: Dict[str, Any] = {
            "CHR": prop["CHR"],
            "INT": prop["INT"],
            "STR": prop["STR"],
            "MNY": prop["MNY"],
            "SPR": prop["SPR"],
            "LIF": prop["LIF"],
            "AGE": prop["AGE"],
            "TLT": talent_ids,
            "EVT": triggered_events,
            "ATLT": talent_ids,
            "AEVT": triggered_events,
            "TMS": tms_val,
            "SUM": _compute_sum(),
        }
        ctx.update(high_stats)
        ctx.update(low_stats)
        return ctx

    def _apply_effect(effect: Optional[Dict[str, Any]]) -> int:
        if not isinstance(effect, dict):
            return 0
        abs_delta = 0
        for k, v in effect.items():
            if k in prop:
                try:
                    dv = int(v)
                except (TypeError, ValueError):
                    continue
                prop[k] += dv
                if k != "LIF":
                    abs_delta += abs(dv)
        _update_extremes()
        return abs_delta

    def _execute_event(eid: int, depth: int = 0) -> Tuple[List[str], bool, int]:
        if depth > 12:
            return [], False, 0
        eid = event_replacements.get(eid, eid)
        ev = dataset.events.get(eid)
        if not ev:
            return [], False, 0

        triggered_events.add(eid)
        texts: List[str] = []
        ev_text = str(ev.get("event", "")).strip()
        if ev_text:
            texts.append(ev_text)

        delta_mag = _apply_effect(ev.get("effect"))
        hit_branch = False

        branches = ev.get("branch")
        if isinstance(branches, list) and branches:
            ctx = _make_ctx()
            for br in branches:
                br_str = str(br)
                if ":" not in br_str:
                    continue
                cond_str, next_id_str = br_str.split(":", 1)
                if check_condition(cond_str, ctx):
                    try:
                        next_id = int(next_id_str.strip())
                    except ValueError:
                        continue
                    hit_branch = True
                    sub_texts, _, sub_delta = _execute_event(next_id, depth + 1)
                    texts.extend(sub_texts)
                    delta_mag += sub_delta
                    break

        if not hit_branch:
            post = str(ev.get("postEvent", "")).strip()
            if post:
                texts.append(post)

        return texts, hit_branch, delta_mag

    _update_extremes()

    timeline_all: List[TimelineNode] = []
    order_seq = 0
    total_events_triggered = 0
    stat_keys_5 = ("CHR", "INT", "STR", "MNY", "SPR")

    def _append_node(age: int, text: str, tag: str, style: str, score: float) -> None:
        nonlocal order_seq
        timeline_all.append(
            TimelineNode(
                age=age,
                text=text,
                tag=tag,
                style=style,
                score=score,
                order=order_seq,
            )
        )
        order_seq += 1

    def _try_revive(age: int) -> bool:
        """Attempt cheat-death hooks in strict priority order:
        神圣斗篷(90033) -> 不死图腾(90031) -> 脚底抹油(90024) -> 神秘陌生人(90036) -> 死猫(90032).
        """
        nonlocal mantle_available, totem_available, grease_available, stranger_charges, cat_lives
        if prop["LIF"] > 0:
            return True

        if mantle_available:
            mantle_available = False
            prop["LIF"] = 1
            triggered_events.add(900902)
            triggered_talents.add(90033)
            _update_extremes()
            _append_node(age, "【神圣斗篷】圣盾破碎，无伤化解了致命灾祸", "免死", "talent", 7.5)
            return True

        if totem_available:
            totem_available = False
            prop["LIF"] = 1
            prop["STR"] += 2
            prop["SPR"] += 1
            triggered_events.add(900901)
            triggered_talents.add(90031)
            _update_extremes()
            _append_node(age, "【不死图腾】金光炸裂！图腾替你挡下了必死之劫", "免死", "talent", 7.5)
            return True

        if grease_available:
            grease_available = False
            prop["LIF"] = 1
            prop["SPR"] += 1
            triggered_events.add(900904)
            triggered_talents.add(90024)
            _update_extremes()
            _append_node(age, "【脚底抹油】三十六计走为上计，你以极帅的姿势逃过一劫", "免死", "talent", 7.0)
            return True

        if stranger_charges > 0 and rng.random() < 0.45:
            stranger_charges -= 1
            prop["LIF"] = 1
            triggered_events.add(900905)
            triggered_talents.add(90036)
            _update_extremes()
            _append_node(age, "【神秘陌生人】一阵神秘的吉他声响起，风衣客现身替你摆平了绝境", "免死", "talent", 7.5)
            return True

        if cat_lives > 0:
            cat_lives -= 1
            prop["LIF"] = 1
            triggered_events.add(900903)
            triggered_talents.add(90032)
            _update_extremes()
            _append_node(
                age,
                f"【死猫】九命发动！你原地复活了（剩余 {cat_lives} 条命）",
                "复活",
                "talent",
                7.5,
            )
            return True

        return False

    loop_guard = 0
    while prop["LIF"] > 0 and prop["AGE"] <= MAX_SIM_AGE and loop_guard < MAX_SIM_AGE * 3:
        loop_guard += 1
        cur_age = prop["AGE"]

        # Hook 90033 (神圣斗篷): refresh 1 shield whenever cur_age // 25 advances
        if 90033 in talent_ids:
            cur_mantle_phase = cur_age // 25
            if cur_mantle_phase != last_mantle_phase:
                mantle_available = True
                last_mantle_phase = cur_mantle_phase

        ctx = _make_ctx()

        for t in drawn_talents:
            tid = t["_id"]
            if tid in triggered_talents:
                continue
            cond = t.get("condition")
            if cond and check_condition(cond, ctx):
                triggered_talents.add(tid)
                if isinstance(t.get("effect"), dict) and t["effect"]:
                    _apply_effect(t["effect"])
                    _append_node(
                        cur_age,
                        f"天赋「{t['name']}」发动：{t.get('description', '')}",
                        "天赋",
                        "talent",
                        6.0,
                    )
                    ctx = _make_ctx()

        if prop["LIF"] <= 0:
            if not _try_revive(cur_age):
                break
            ctx = _make_ctx()

        pool = dataset.age_events.get(cur_age, [])
        eligible: List[Tuple[int, float]] = []

        for eid, weight in pool:
            if weight <= 0:
                continue
            ev = dataset.events.get(eid)
            if not ev:
                continue
            if ev.get("NoRandom"):
                continue
            inc = ev.get("include")
            if inc and not check_condition(inc, ctx):
                continue
            exc = ev.get("exclude")
            if exc and check_condition(exc, ctx):
                continue
            eff_weight = weight
            if eff_weight < 1000.0:
                aff = dataset.event_stat_affinity.get(eid)
                if aff:
                    hi_keys, lo_keys = aff
                    if any(prop[k] >= 8 for k in hi_keys):
                        eff_weight *= 4.0
                    elif any(prop[k] <= 2 for k in lo_keys):
                        eff_weight *= 3.0
            eligible.append((eid, eff_weight))

        if eligible:
            eids = [x[0] for x in eligible]
            weights = [x[1] for x in eligible]
            chosen_eid = rng.choices(eids, weights=weights, k=1)[0]
            before_stats = {k: prop[k] for k in stat_keys_5}
            texts, hit_branch, delta_mag = _execute_event(chosen_eid)
            total_events_triggered += 1

            stat_deltas = {k: prop[k] - before_stats[k] for k in stat_keys_5}
            net_gain = sum(stat_deltas.values())
            crit_triggered = False

            # Hook 90030 (珠光莲花): 25% chance to double positive stat gains on net positive events
            if 90030 in talent_ids and net_gain > 0 and rng.random() < 0.25:
                for k, dv in stat_deltas.items():
                    if dv > 0:
                        prop[k] += dv
                        delta_mag += dv
                crit_triggered = True
                triggered_talents.add(90030)

            # Hook 90022 (经验修补): INT gain also repairs STR +1
            if 90022 in talent_ids and stat_deltas["INT"] > 0:
                prop["STR"] += 1
                triggered_talents.add(90022)

            # Hook 90016 (卡文迪什状态): net positive gain grants +1 to highest stat
            if 90016 in talent_ids and gros_michel_extinct and not cavendish_destroyed and net_gain > 0:
                main_stat = max(stat_keys_5, key=lambda k: prop[k])
                prop[main_stat] += 1

            _update_extremes()

            combined_text = " ".join(texts).strip()
            if crit_triggered and combined_text:
                combined_text = f"{combined_text}（珠光暴击！）"

            is_lethal = prop["LIF"] <= 0
            if combined_text:
                score = 1.0
                tag = ""
                style = "normal"

                if cur_age == 0 and order_seq == 0:
                    tag = "出生"
                    style = "rare"
                    score = 10.0
                elif is_lethal:
                    tag = "险境"
                    style = "bad"
                    score = 6.5
                else:
                    if cur_age >= 100:
                        score += 4.0
                        tag = "修仙"
                        style = "rare"
                    if hit_branch:
                        score += 3.2
                        if not tag:
                            tag = "分支"
                            style = "branch"
                    if crit_triggered:
                        score += 2.5
                        if not tag:
                            tag = "暴击"
                            style = "talent"
                    if delta_mag >= 3:
                        score += 2.5
                        if not tag:
                            tag = "转折"
                            style = "rare"
                    if any(kw in combined_text for kw in _HIGHLIGHT_KEYWORDS):
                        score += 2.2
                        if not tag:
                            tag = "奇遇"
                            style = "rare"
                    aff = dataset.event_stat_affinity.get(chosen_eid)
                    if aff:
                        hi_keys, lo_keys = aff
                        hi_hit = next((k for k in hi_keys if before_stats.get(k, 0) >= 8), None)
                        lo_hit = next((k for k in lo_keys if before_stats.get(k, 0) <= 2), None)
                        if hi_hit:
                            score += 2.5
                            if not tag:
                                _hi_tags = {"INT": "智识", "CHR": "颜值", "STR": "体魄", "MNY": "豪门", "SPR": "心境"}
                                tag = _hi_tags.get(hi_hit, "天赋异禀")
                                style = "rare"
                        elif lo_hit:
                            score += 2.2
                            if not tag:
                                tag = "逆境"
                                style = "bad"

                _append_node(cur_age, combined_text, tag, style, score)

            if is_lethal:
                if not _try_revive(cur_age):
                    if timeline_all:
                        timeline_all[-1].tag = "终章"
                        timeline_all[-1].style = "ending"
                        timeline_all[-1].score = 10.0
                    break

        if prop["LIF"] <= 0:
            if not _try_revive(cur_age):
                break

        # End-of-year passive & probabilistic talent hooks (while alive)
        # Hook 90008 (利滚利): age >= 20, every 5 years, if MNY >= 6 -> MNY += 2
        if 90008 in talent_ids and cur_age >= 20 and cur_age % 5 == 0 and prop["MNY"] >= 6:
            prop["MNY"] += 2
            triggered_talents.add(90008)

        # Hook 90009 (代谢增速器): age > 0, every 4 years -> STR += 1, SPR += 1
        if 90009 in talent_ids and cur_age > 0 and cur_age % 4 == 0:
            prop["STR"] += 1
            prop["SPR"] += 1
            triggered_talents.add(90009)

        # Hook 90012 (白痴学者): age >= 12 and INT <= 3 -> 25% chance random MNY/CHR/SPR +2
        if 90012 in talent_ids and cur_age >= 12 and prop["INT"] <= 3 and rng.random() < 0.25:
            lucky_stat = rng.choice(("MNY", "CHR", "SPR"))
            prop[lucky_stat] += 2
            triggered_talents.add(90012)

        # Hook 90016 (大麦克香蕉 -> 卡文迪什)
        if 90016 in talent_ids:
            if not gros_michel_extinct:
                if cur_age >= 16 and rng.random() < (1.0 / 6.0):
                    gros_michel_extinct = True
                    triggered_events.add(900906)
                    triggered_talents.add(90016)
                    _append_node(
                        cur_age,
                        "【大麦克香蕉】灭绝！但冥冥中解锁了传奇【卡文迪什】",
                        "异变",
                        "talent",
                        7.5,
                    )
            elif not cavendish_destroyed:
                if rng.random() < 0.001:
                    cavendish_destroyed = True
                    triggered_events.add(900907)
                    _append_node(
                        cur_age,
                        "【卡文迪什】千分之一的概率降临！你的传奇香蕉化作金光自毁消散",
                        "奇迹",
                        "rare",
                        8.5,
                    )

        # Hook 90034 (银河大乐透): age >= 15, not exploded, 15% trigger (75% jackpot / 25% explode)
        if 90034 in talent_ids and cur_age >= 15 and not lotto_exploded and rng.random() < 0.15:
            triggered_talents.add(90034)
            if rng.random() < 0.75:
                for k in rng.sample(stat_keys_5, 2):
                    prop[k] += 2
            else:
                prop["MNY"] -= 3
                prop["STR"] -= 2
                prop["SPR"] -= 2
                lotto_exploded = True
                triggered_events.add(900908)
                _append_node(
                    cur_age,
                    "【银河大乐透】乐透当场炸毁，存款与精力瞬间蒸发！",
                    "波折",
                    "bad",
                    7.0,
                )

        # Hook 90015 (钢铁意志): floor SPR at 2 if <= 0 after year resolution
        if 90015 in talent_ids and prop["SPR"] <= 0:
            prop["SPR"] = 2
            triggered_talents.add(90015)

        if prop["AGE"] == cur_age:
            prop["AGE"] += 1
        _update_extremes()

    if prop["LIF"] > 0 and prop["AGE"] > MAX_SIM_AGE:
        prop["AGE"] = MAX_SIM_AGE
        _update_extremes()
        timeline_all.append(
            TimelineNode(
                age=MAX_SIM_AGE,
                text="历经五百载尘世与仙途，你超脱轮回，化作一段不朽传说。",
                tag="终章",
                style="ending",
                score=10.0,
                order=order_seq,
            )
        )
    elif timeline_all and timeline_all[-1].style != "ending":
        timeline_all[-1].tag = "终章"
        timeline_all[-1].style = "ending"
        timeline_all[-1].score = 10.0

    final_age = prop["AGE"]
    sum_score = _compute_sum()
    age_judge, age_grade = _judge_value(dataset, "AGE", final_age)
    sum_judge, sum_grade = _judge_value(dataset, "SUM", sum_score)
    rank = _compute_rank(sum_score)

    stat_rows: List[StatEvaluation] = []
    for key, label in STAT_META:
        final_v = prop[key]
        base_v = base_stats[key]
        judge, grade = _judge_value(dataset, key, final_v)
        pct = min(100, max(4 if final_v > 0 else 0, round(max(0, final_v) / 12 * 100)))
        stat_rows.append(
            StatEvaluation(
                key=key,
                label=label,
                base=base_v,
                final=final_v,
                judge=judge,
                grade=grade,
                pct=pct,
            )
        )

    final_ctx = _make_ctx()
    unlocked: List[AchievementItem] = []
    for ach in dataset.achievements:
        cond = ach.get("condition")
        if cond and check_condition(cond, final_ctx):
            g = ach["_grade"]
            unlocked.append(
                AchievementItem(
                    id=ach["_id"],
                    name=str(ach.get("name", "")),
                    description=str(ach.get("description", "")),
                    grade=g,
                    grade_label=GRADE_LABELS.get(g, "普通"),
                )
            )
    unlocked.sort(key=lambda a: (-a.grade, a.id))
    featured_achievements = unlocked[:4]

    talent_items = [
        TalentItem(
            id=t["_id"],
            name=str(t.get("name", "")),
            description=str(t.get("description", "")),
            grade=t["_grade"],
            grade_label=GRADE_LABELS.get(t["_grade"], "普通"),
            triggered=(t["_id"] in triggered_talents),
            source=t.get("_source", ""),
        )
        for t in drawn_talents
    ]

    selected_timeline = _select_timeline(timeline_all, min_count=10, max_count=14)
    epitaph = _build_epitaph(final_age, age_judge, sum_judge, sum_score, featured_achievements)

    return LifeSummary(
        player_name=player_name,
        theme=theme,
        is_custom_stats=is_custom,
        final_age=final_age,
        age_judge=age_judge,
        age_grade=age_grade,
        sum_score=sum_score,
        sum_judge=sum_judge,
        sum_grade=sum_grade,
        rank=rank,
        talents=talent_items,
        stat_rows=stat_rows,
        achievements=featured_achievements,
        total_achievements=len(unlocked),
        events=selected_timeline,
        total_events_count=total_events_triggered,
        epitaph=epitaph,
        base_stats=base_stats,
        final_stats={k: prop[k] for k in ("CHR", "INT", "STR", "MNY", "SPR")},
        all_achievement_ids=[a.id for a in unlocked],
    )
