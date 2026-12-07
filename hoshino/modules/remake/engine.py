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
    "B": {0: 45, 1: 38, 2: 17},
    "A": {0: 25, 1: 40, 2: 35},
    "S": {0: 12, 1: 28, 2: 40, 3: 20},
    "SSR": {0: 5, 1: 18, 2: 42, 3: 35},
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
        for k, v in self.talents_raw.items():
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
            grade = int(v.get("grade", 0))
            item["_grade"] = max(0, min(3, grade))
            self.talents[tid] = item
            self.talents_by_grade[item["_grade"]].append(tid)

        # Normalize age pools: age -> list[(event_id, weight)]
        self.age_events: Dict[int, List[Tuple[int, float]]] = {}
        for k, v in self.age_raw.items():
            try:
                age_num = int(v.get("age", k))
            except (TypeError, ValueError):
                continue
            pool: List[Tuple[int, float]] = []
            for entry in v.get("event", []):
                if isinstance(entry, int):
                    pool.append((entry, 1.0))
                elif isinstance(entry, str):
                    if "*" in entry:
                        id_part, w_part = entry.split("*", 1)
                        try:
                            pool.append((int(id_part.strip()), max(0.0, float(w_part.strip()))))
                        except ValueError:
                            continue
                    else:
                        try:
                            pool.append((int(entry.strip()), 1.0))
                        except ValueError:
                            continue
            self.age_events[age_num] = pool

        # Normalize achievements
        self.achievements: List[Dict[str, Any]] = []
        for k, v in self.achievements_raw.items():
            try:
                aid = int(v.get("id", k))
            except (TypeError, ValueError):
                continue
            item = dict(v)
            item["_id"] = aid
            item["_grade"] = max(0, min(3, int(v.get("grade", 0))))
            self.achievements.append(item)


_DATASET_CACHE: Dict[str, ThemeDataset] = {}


def load_dataset(theme: str = DEFAULT_THEME) -> ThemeDataset:
    if theme not in _DATASET_CACHE:
        theme_dir = DATA_ROOT / theme
        if not theme_dir.is_dir():
            theme_dir = DATA_ROOT / DEFAULT_THEME
        _DATASET_CACHE[theme] = ThemeDataset(theme_dir)
    return _DATASET_CACHE[theme]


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
        tid = rng.choice(pool)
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

    while prop["LIF"] > 0 and prop["AGE"] <= MAX_SIM_AGE:
        cur_age = prop["AGE"]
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
                    timeline_all.append(
                        TimelineNode(
                            age=cur_age,
                            text=f"天赋「{t['name']}」发动：{t.get('description', '')}",
                            tag="天赋",
                            style="talent",
                            score=6.0,
                            order=order_seq,
                        )
                    )
                    order_seq += 1
                    ctx = _make_ctx()

        if prop["LIF"] <= 0:
            break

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
            eligible.append((eid, weight))

        if eligible:
            eids = [x[0] for x in eligible]
            weights = [x[1] for x in eligible]
            chosen_eid = rng.choices(eids, weights=weights, k=1)[0]
            texts, hit_branch, delta_mag = _execute_event(chosen_eid)
            total_events_triggered += 1

            combined_text = " ".join(texts).strip()
            if combined_text:
                is_death = prop["LIF"] <= 0
                score = 1.0
                tag = ""
                style = "normal"

                if cur_age == 0 and order_seq == 0:
                    tag = "出生"
                    style = "rare"
                    score = 10.0
                elif is_death:
                    tag = "终章"
                    style = "ending"
                    score = 10.0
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

                timeline_all.append(
                    TimelineNode(
                        age=cur_age,
                        text=combined_text,
                        tag=tag,
                        style=style,
                        score=score,
                        order=order_seq,
                    )
                )
                order_seq += 1

        if prop["LIF"] <= 0:
            break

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
    )
