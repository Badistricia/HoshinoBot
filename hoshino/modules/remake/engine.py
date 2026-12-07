# -*- coding: utf-8 -*-
"""Life simulation engine for the remake (人生重开模拟器) plugin."""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import data

MAX_AGE = 110
MIN_MILESTONES = 9
MAX_MILESTONES = 12
TOTAL_STAT_POINTS = 20
MAX_SINGLE_STAT = 10


@dataclass(frozen=True)
class Talent:
    id: str
    name: str
    description: str
    rarity: str
    modifiers: Dict[str, int] = field(default_factory=dict)

    @property
    def rarity_label(self) -> str:
        return data.RARITY_META.get(self.rarity, {}).get("label", "普通")


@dataclass(frozen=True)
class LifeEvent:
    age: int
    stage: str
    text: str
    rarity: str = "normal"  # "normal" | "rare" | "bad" | "ending"

    @property
    def tag_label(self) -> str:
        return {
            "rare": "高光",
            "bad": "波折",
            "ending": "终章",
        }.get(self.rarity, "")


@dataclass
class LifeSummary:
    player_name: str
    talents: List[Talent]
    base_stats: Dict[str, int]
    final_stats: Dict[str, int]
    events: List[LifeEvent]
    final_age: int
    ending_name: str
    life_title: str
    epitaph: str
    score: int
    rank: str
    is_custom_stats: bool = False


def _clamp_stat(val: int, low: int = 0, high: int = 20) -> int:
    return max(low, min(high, val))


def _pick_talents(count: int = 3) -> List[Talent]:
    pool = list(data.TALENTS)
    chosen: List[Talent] = []
    for _ in range(count):
        weights = [data.RARITY_WEIGHTS.get(item["rarity"], 10) for item in pool]
        picked = random.choices(pool, weights=weights, k=1)[0]
        pool.remove(picked)
        chosen.append(
            Talent(
                id=picked["id"],
                name=picked["name"],
                description=picked["description"],
                rarity=picked["rarity"],
                modifiers=dict(picked.get("modifiers", {})),
            )
        )
    rarity_order = {"legendary": 0, "epic": 1, "rare": 2, "common": 3}
    chosen.sort(key=lambda t: rarity_order.get(t.rarity, 9))
    return chosen


def _random_stats() -> Tuple[int, int, int, int]:
    """Uniformly sample 4 integers in [0, 10] summing to 20."""
    for _ in range(500):
        a = random.randint(0, MAX_SINGLE_STAT)
        b = random.randint(0, MAX_SINGLE_STAT)
        c = random.randint(0, MAX_SINGLE_STAT)
        d = TOTAL_STAT_POINTS - (a + b + c)
        if 0 <= d <= MAX_SINGLE_STAT:
            vals = [a, b, c, d]
            random.shuffle(vals)
            return (vals[0], vals[1], vals[2], vals[3])
    return (5, 5, 5, 5)


def _validate_stats(stats: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    if len(stats) != 4:
        raise ValueError("属性必须包含 4 个整数（颜值、智力、体质、家境）。")
    for val in stats:
        if not isinstance(val, int) or val < 0 or val > MAX_SINGLE_STAT:
            raise ValueError(f"每项属性必须在 0 到 {MAX_SINGLE_STAT} 之间。")
    if sum(stats) != TOTAL_STAT_POINTS:
        raise ValueError(f"四项属性总和必须恰好为 {TOTAL_STAT_POINTS}（当前为 {sum(stats)}）。")
    return stats


def _get_stage(age: int) -> Tuple[str, str]:
    for key, label, lo, hi in data.LIFE_STAGES:
        if lo <= age <= hi:
            return key, label
    return "senior", "晚年期"


def _matches_requirements(item: Dict[str, Any], cur_stats: Dict[str, int]) -> bool:
    for stat_k, min_v in item.get("min_stats", {}).items():
        if cur_stats.get(stat_k, 0) < min_v:
            return False
    for stat_k, max_v in item.get("max_stats", {}).items():
        if cur_stats.get(stat_k, 0) > max_v:
            return False
    any_max = item.get("max_stats_any")
    if any_max:
        if not any(cur_stats.get(stat_k, 0) <= max_v for stat_k, max_v in any_max.items()):
            return False
    return True


def _birth_event(cur_stats: Dict[str, int], talents: Sequence[Talent]) -> LifeEvent:
    wealth = cur_stats["wealth"]
    charm = cur_stats["charm"]
    talent_names = "、".join(t.name for t in talents)
    if wealth >= 9:
        desc = f"在顶级私立产房降生，窗外停着家族直升机，觉醒天赋【{talent_names}】。"
        rarity = "rare"
    elif wealth <= 2:
        desc = f"在朴素温馨的小屋里呱呱坠地，虽然家境清贫，但觉醒了天赋【{talent_names}】。"
        rarity = "normal"
    elif charm >= 9:
        desc = f"刚出生就把产房护士萌得合不拢嘴，天生携带天赋【{talent_names}】。"
        rarity = "rare"
    else:
        desc = f"随着一声响亮的啼哭来到新世界，初始觉醒天赋【{talent_names}】。"
        rarity = "normal"
    return LifeEvent(age=0, stage="幼年期", text=desc, rarity=rarity)


def _try_trigger_ending(
    age: int,
    cur_stats: Dict[str, int],
    talent_ids: Set[str],
) -> Optional[Dict[str, Any]]:
    """Check whether a special or natural ending triggers at this age."""
    if age >= MAX_AGE:
        # Force deterministic clean termination at MAX_AGE
        return next(e for e in data.ENDINGS if e["id"] == "centenarian")

    candidates: List[Tuple[Dict[str, Any], float]] = []
    for ending in data.ENDINGS:
        if not (ending["min_age"] <= age <= ending["max_age"]):
            continue
        if not _matches_requirements(ending, cur_stats):
            continue

        prob = float(ending["base_prob"])
        boost_ids: Set[str] = set(ending.get("talent_boost", ()))
        if boost_ids & talent_ids:
            prob *= 1.8
        # Gradually increase natural aging probability past 74
        if age >= 74 and ending["id"] in {"peaceful_bliss", "normal_sunset", "centenarian"}:
            prob += (age - 74) * 0.012
        candidates.append((ending, min(0.85, prob)))

    random.shuffle(candidates)
    for ending, prob in candidates:
        if random.random() < prob:
            return ending
    return None


def _pick_year_event(
    age: int,
    stage_key: str,
    stage_label: str,
    cur_stats: Dict[str, int],
    used_ids: Set[str],
) -> LifeEvent:
    pool = data.STAGE_EVENTS.get(stage_key, [])
    eligible = [
        ev for ev in pool
        if ev["id"] not in used_ids and _matches_requirements(ev, cur_stats)
    ]
    if not eligible:
        eligible = [ev for ev in pool if _matches_requirements(ev, cur_stats)]
    if not eligible:
        eligible = list(pool)

    if eligible:
        weights = [14 if ev.get("rarity") == "rare" else 10 for ev in eligible]
        chosen = random.choices(eligible, weights=weights, k=1)[0]
        used_ids.add(chosen["id"])
        for stat_k, delta_v in chosen.get("delta", {}).items():
            cur_stats[stat_k] = _clamp_stat(cur_stats.get(stat_k, 0) + delta_v)
        return LifeEvent(
            age=age,
            stage=stage_label,
            text=chosen["text"],
            rarity=chosen.get("rarity", "normal"),
        )

    return LifeEvent(
        age=age,
        stage=stage_label,
        text="这一年风平浪静，你在日常点滴里稳稳攒下了一点生活经验。",
        rarity="normal",
    )


def _select_milestones(raw_history: List[LifeEvent]) -> List[LifeEvent]:
    """Select 9-12 representative highlight milestones from the full life log."""
    if len(raw_history) <= MAX_MILESTONES:
        return list(raw_history)

    target_count = 11 if len(raw_history) >= 35 else 10
    target_count = max(MIN_MILESTONES, min(MAX_MILESTONES, target_count))

    selected_indices: Set[int] = {0, len(raw_history) - 1}

    # Ensure at least one highlight from each visited life stage
    stage_buckets: Dict[str, List[int]] = {}
    for idx in range(1, len(raw_history) - 1):
        ev = raw_history[idx]
        stage_buckets.setdefault(ev.stage, []).append(idx)

    for indices in stage_buckets.values():
        rare_indices = [i for i in indices if raw_history[i].rarity in ("rare", "bad")]
        pick_pool = rare_indices if rare_indices else indices
        selected_indices.add(random.choice(pick_pool))
        if len(selected_indices) >= target_count:
            break

    # Prioritize remaining rare/bad highlights
    if len(selected_indices) < target_count:
        extra_highlights = [
            i for i in range(1, len(raw_history) - 1)
            if i not in selected_indices and raw_history[i].rarity in ("rare", "bad")
        ]
        random.shuffle(extra_highlights)
        for idx in extra_highlights:
            selected_indices.add(idx)
            if len(selected_indices) >= target_count:
                break

    # Fill any remaining slots evenly across timeline
    if len(selected_indices) < target_count:
        remaining = target_count - len(selected_indices)
        candidates = [i for i in range(1, len(raw_history) - 1) if i not in selected_indices]
        if candidates:
            step = max(1, len(candidates) // remaining)
            for pos in range(0, len(candidates), step):
                selected_indices.add(candidates[pos])
                if len(selected_indices) >= target_count:
                    break
            while len(selected_indices) < target_count and len(selected_indices) < len(raw_history):
                for idx in candidates:
                    if idx not in selected_indices:
                        selected_indices.add(idx)
                        break

    ordered = sorted(selected_indices)[:MAX_MILESTONES]
    return [raw_history[i] for i in ordered]


def _evaluate_rank(score: int) -> Tuple[str, str, str]:
    for rank, threshold, default_title, default_epitaph in data.RANK_RULES:
        if score >= threshold:
            return rank, default_title, default_epitaph
    return "D", "速通体验", "这一周目权当热身了，快按下按钮再来一把吧！"


def simulate_life(
    player_name: str,
    stats: Optional[Tuple[int, int, int, int]] = None,
) -> LifeSummary:
    """Run a complete life simulation and return a structured LifeSummary."""
    clean_name = (player_name or "无名旅人").strip()[:24] or "无名旅人"
    is_custom = stats is not None
    base_tuple = _validate_stats(stats) if stats is not None else _random_stats()

    base_stats = {
        "charm": base_tuple[0],
        "intel": base_tuple[1],
        "strength": base_tuple[2],
        "wealth": base_tuple[3],
    }

    talents = _pick_talents(3)
    talent_ids = {t.id for t in talents}

    cur_stats: Dict[str, int] = {
        "charm": base_stats["charm"],
        "intel": base_stats["intel"],
        "strength": base_stats["strength"],
        "wealth": base_stats["wealth"],
        "luck": 5,
    }
    for talent in talents:
        for stat_k, delta_v in talent.modifiers.items():
            cur_stats[stat_k] = _clamp_stat(cur_stats.get(stat_k, 0) + delta_v)

    raw_history: List[LifeEvent] = [_birth_event(cur_stats, talents)]
    used_event_ids: Set[str] = set()
    chosen_ending: Optional[Dict[str, Any]] = None
    final_age = 0

    for age in range(1, MAX_AGE + 1):
        stage_key, stage_label = _get_stage(age)
        ending = _try_trigger_ending(age, cur_stats, talent_ids)
        if ending is not None:
            chosen_ending = ending
            final_age = age
            ending_text = random.choice(ending["texts"])
            raw_history.append(
                LifeEvent(age=age, stage=stage_label, text=ending_text, rarity="ending")
            )
            break

        ev = _pick_year_event(age, stage_key, stage_label, cur_stats, used_event_ids)
        raw_history.append(ev)
        final_age = age

    if chosen_ending is None:
        chosen_ending = next(e for e in data.ENDINGS if e["id"] == "normal_sunset")
        _, stage_label = _get_stage(final_age)
        raw_history.append(
            LifeEvent(
                age=final_age,
                stage=stage_label,
                text=random.choice(chosen_ending["texts"]),
                rarity="ending",
            )
        )

    milestones = _select_milestones(raw_history)

    rarity_pts_map = {"common": 2, "rare": 5, "epic": 9, "legendary": 15}
    talent_pts = sum(rarity_pts_map.get(t.rarity, 2) for t in talents)
    rare_milestones_count = sum(1 for ev in milestones if ev.rarity == "rare")
    stat_sum = min(65, sum(cur_stats[k] for k in ("charm", "intel", "strength", "wealth", "luck")))
    ending_bonus = int(chosen_ending.get("score_bonus", 0))

    raw_score = round(final_age * 0.30 + stat_sum * 0.85 + talent_pts + rare_milestones_count * 3 + ending_bonus)
    score = max(15, min(199, raw_score))

    rank, rank_title, rank_epitaph = _evaluate_rank(score)
    ending_titles = chosen_ending.get("titles") or [rank_title]
    ending_epitaphs = chosen_ending.get("epitaphs") or [rank_epitaph]

    life_title = random.choice(ending_titles)
    epitaph = random.choice(ending_epitaphs)

    return LifeSummary(
        player_name=clean_name,
        talents=talents,
        base_stats=base_stats,
        final_stats=cur_stats,
        events=milestones,
        final_age=final_age,
        ending_name=chosen_ending["name"],
        life_title=life_title,
        epitaph=epitaph,
        score=score,
        rank=rank,
        is_custom_stats=is_custom,
    )
