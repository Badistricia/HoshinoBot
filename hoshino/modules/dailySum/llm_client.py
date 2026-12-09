"""Async DeepSeek (OpenAI-compatible) LLM client returning structured JSON summaries."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx

from . import config
from .store import CN_TZ

logger = logging.getLogger("dailySum.llm")

SYSTEM_PROMPT = """你是这个 QQ 群的吃瓜小报主编，性格幽默懂二次元和群友黑话，说话像真人群友一样自然，绝不写官腔套话。
请根据提供的群聊记录，严格输出一个合法的 JSON 对象（不要输出任何 Markdown 围栏或多余解释），字段结构如下：
{
  "headline": "一句有梗、抓眼球的小报标题（18字以内，禁止'今日群聊总结'这类废话）",
  "vibe": "今日群聊氛围标签（2~6字，如：疯狂整活 / 深夜玉玉 / 摸鱼吃瓜 / 暴论频出）",
  "overview": "2句大白话导语，直接点出今天群里最大的乐子或瓜（75字以内）",
  "topics": [
    {
      "title": "话题小标题（12字以内，有画面感）",
      "summary": "像跟缺席的群友转述八卦一样讲清起因、反转和笑点（65字以内）",
      "participants": ["主要参与群友昵称1", "昵称2"],
      "heat": "高 / 中"
    }
  ],
  "golden_quotes": [
    {
      "speaker": "发言人昵称",
      "quote": "原话或精炼后的神回复/暴论（50字以内）"
    }
  ]
}
硬性要求：
1. 严禁出现"群友们围绕XX展开了热烈讨论""氛围融洽""增进了交流"等 AI 官腔套话；
2. topics 提炼 3~5 个真正有内容的话题，不流水账、不硬凑；
3. golden_quotes 只选 2~3 条最离谱/最搞笑/最扎心的真实原话，禁止杜撰。"""


class MissingApiKeyError(RuntimeError):
    pass


def _build_transcript(messages: List[Dict[str, Any]]) -> str:
    # Sample evenly if too many messages to preserve full-day coverage
    if len(messages) > config.LLM_MAX_INPUT_MESSAGES:
        step = len(messages) / config.LLM_MAX_INPUT_MESSAGES
        sampled = [messages[int(i * step)] for i in range(config.LLM_MAX_INPUT_MESSAGES)]
    else:
        sampled = messages

    lines: List[str] = []
    total_chars = 0
    for m in sampled:
        t_str = datetime.fromtimestamp(m["created_at"], tz=CN_TZ).strftime("%H:%M")
        line = f"[{t_str}] {m['nickname']}: {m['content']}"
        if total_chars + len(line) > config.LLM_MAX_INPUT_CHARS:
            break
        lines.append(line)
        total_chars += len(line) + 1
    return "\n".join(lines)


def _extract_json(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    # Strip optional ```json ... ``` fences
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM did not return a JSON object")
    return data


async def summarize_messages(
    group_name: str,
    period_label: str,
    report_type: str,
    messages: List[Dict[str, Any]],
) -> Dict[str, Any]:
    llm_cfg = config.get_llm_config()
    api_key = llm_cfg["api_key"]
    if not api_key:
        raise MissingApiKeyError("尚未配置 DeepSeek API Key，请在 dailySum/secrets.json 中填写 api_key。")

    transcript = _build_transcript(messages)
    user_prompt = (
        f"群名：{group_name}\n"
        f"报告类型：{report_type}（{period_label}）\n"
        f"消息总数：{len(messages)} 条\n\n"
        f"聊天记录如下：\n{transcript}"
    )

    endpoint = f"{llm_cfg['base_url']}/chat/completions"
    payload = {
        "model": llm_cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.6,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    client_kwargs: Dict[str, Any] = {
        "timeout": config.LLM_TIMEOUT_SECONDS,
        "follow_redirects": True,
    }
    if llm_cfg["proxy"]:
        client_kwargs["proxy"] = llm_cfg["proxy"]

    async with httpx.AsyncClient(**client_kwargs) as client:
        resp = await client.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()

    content = body["choices"][0]["message"]["content"]
    parsed = _extract_json(content)

    # Normalize fields defensively
    return {
        "headline": str(parsed.get("headline") or f"{group_name} {report_type}"),
        "vibe": str(parsed.get("vibe") or "热闹水群"),
        "overview": str(parsed.get("overview") or ""),
        "topics": list(parsed.get("topics") or [])[:6],
        "golden_quotes": list(parsed.get("golden_quotes") or [])[:4],
    }
