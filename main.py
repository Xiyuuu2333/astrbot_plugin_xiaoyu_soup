from __future__ import annotations

import asyncio
import json
import random
import re
import time
from pathlib import Path
from typing import Any

import aiohttp

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, Plain, Reply
from astrbot.api.star import Context, Star, register

from .puzzles import BUILTIN_PUZZLES, load_all_puzzles


ASTRBOT_DATA_ROOT = Path.home() / ".astrbot" / "data"
CMD_CFG_PATH = ASTRBOT_DATA_ROOT / "cmd_config.json"
PLUGIN_DATA_DIR = ASTRBOT_DATA_ROOT / "plugin_data" / "astrbot_plugin_xiaoyu_soup"
STATE_PATH = PLUGIN_DATA_DIR / "state.json"

VERDICT_BADGES: dict[str, str] = {
    "yes": "✅ 是",
    "no": "❌ 不是",
    "irrelevant": "⚪ 无关",
    "partial": "🟡 接近了（部分正确）",
    "compound": "❓ 请一次只问一个问题哦",
}

_START_CMD_RE = re.compile(
    r"^/?(?:(?:再|帮我|给我|我想|想|一起|大家)?(?:开|来|出|整|搞|玩|炖|熬)(?:一?[个把盘局锅碗道份])?(?:(清汤|红汤|脑洞|精选|ai|AI|现编|原创|随机)\s*)?海龟汤(?:玩玩|吧|呀|呗|啊|嘛|哦|～|~)*|开汤|开一锅汤|海龟汤(?:吧|呀|呗|啊|～|~)*)(?:\s+(清汤|红汤|脑洞|精选|ai|AI|现编|原创|随机))?$",
    re.IGNORECASE,
)
_GUESS_RE = re.compile(r"^(?:猜|我猜|真相|推理|还原|验证)[：:\s]+(.+)$", re.DOTALL)
_ASK_RE = re.compile(r"^(?:问|提问)[：:\s]+(.+)$", re.DOTALL)
_SUBMIT_CMD_RE = re.compile(r"^/?(?:出汤|投稿海龟汤)(?:\s+(\d{5,15}))?(?:\s*\n([\s\S]+))?$")

_HELP_TEXT = (
    "🥣 夕小语海龟汤玩法指南\n"
    "━━━━━━━━━━━━━━\n"
    "【开局】\n"
    "• 开汤 / @夕小语 来道海龟汤（从 214 道完整题库随机抽题）\n"
    "• 开汤 清汤 / 红汤 / 脑洞 / 精选（指定口味）\n"
    "• 开汤 AI（夕小语现场原创一锅新汤）\n\n"
    "【游戏进行中】\n"
    "• @夕小语 + 问题 或 问 <问题>：提「是/否」问题\n"
    "• 猜 <你的推理>：提交完整真相（猜中自动结算）\n"
    "• 汤面：重看本题汤面\n"
    "• 线索：查看已确认的「是/接近」线索板\n"
    "• 提示：获取一条渐进提示（每局最多 3 次）\n"
    "• 揭晓 / 结束海龟汤：提前看汤底并结束本局\n"
    "• 汤王榜：查看本群喝汤排行榜\n\n"
    "【隐藏玩法：神秘汤主】\n"
    "• 私聊夕小语发送「出汤」，可把你自备的汤面+汤底交给我，由我在群里匿名代主持！"
)


def _extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        try:
            obj = json.loads(fenced.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def _is_at_bot(event: AstrMessageEvent) -> bool:
    try:
        self_id = str(event.get_self_id() or "").strip()
        for seg in event.get_messages():
            if isinstance(seg, At):
                qq = str(getattr(seg, "qq", "") or "").strip()
                if self_id and qq == self_id:
                    return True
    except Exception:
        pass
    try:
        return bool(getattr(event, "is_at_or_wake_command", False))
    except Exception:
        return False


def _clean_text(event: AstrMessageEvent) -> str:
    """Return message text with leading @mentions stripped cleanly."""
    parts: list[str] = []
    try:
        for seg in event.get_messages():
            if isinstance(seg, Plain):
                parts.append(getattr(seg, "text", "") or "")
    except Exception:
        pass
    text = "".join(parts).strip()
    if not text:
        text = (event.message_str or "").strip()
    text = re.sub(r"^@\S+\s*", "", text).strip()
    return text


def _session_key(event: AstrMessageEvent) -> str:
    if event.is_private_chat():
        return f"private:{event.get_sender_id()}"
    return f"group:{event.get_group_id()}"


def _quote_result(event: AstrMessageEvent, text: str):
    """Quote the triggering message in group chat so replies match each question clearly."""
    msg_id = getattr(getattr(event, "message_obj", None), "message_id", None)
    if not event.is_private_chat() and msg_id is not None and str(msg_id).strip():
        return event.chain_result([Reply(id=msg_id), Plain(text)])
    return event.plain_result(text)


@register(
    "astrbot_plugin_xiaoyu_soup",
    "Xiyuuu2333",
    "夕小语定制版群聊文字海龟汤：内置 214 道题库 + AI 原创出汤 + 群友私聊投稿代主持 + 线索板与汤王榜。",
    "1.0.0",
    "https://github.com/Xiyuuu2333/astrbot_plugin_xiaoyu_soup",
)
class XiaoyuTurtleSoup(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        PLUGIN_DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}
        self._puzzles: list[dict[str, Any]] = load_all_puzzles()
        self._state: dict[str, Any] = self._load_state()
        logger.info(
            f"[XiaoyuSoup] 夕小语群聊海龟汤插件已启动（题库共 {len(self._puzzles)} 题，"
            f"其中精选 {len(BUILTIN_PUZZLES)} 题，裁判源={self._cfg('provider_source_id', 'qwen')}/{self._cfg('judge_model', 'qwen3.7-flash')}）"
        )

    def _cfg(self, key: str, default: Any) -> Any:
        try:
            val = self.config.get(key, default)
            return default if val is None else val
        except Exception:
            return default

    def _lock_for(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    def _load_state(self) -> dict[str, Any]:
        default = {"active_games": {}, "played_ids": {}, "leaderboard": {}}
        if not STATE_PATH.is_file():
            return default
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in default.items():
                    data.setdefault(k, v)
                return data
        except Exception as e:
            logger.warning(f"[XiaoyuSoup] 读取状态文件失败，使用空状态: {e}")
        return default

    def _save_state(self) -> None:
        try:
            PLUGIN_DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(STATE_PATH)
        except Exception as e:
            logger.warning(f"[XiaoyuSoup] 保存状态文件失败: {e}")

    def _get_api_creds(self) -> tuple[str, str, str] | None:
        """Read (api_base, api_key, proxy) from AstrBot cmd_config.json."""
        if not CMD_CFG_PATH.is_file():
            return None
        target_id = str(self._cfg("provider_source_id", "qwen") or "qwen").strip()
        try:
            cfg = json.loads(CMD_CFG_PATH.read_text(encoding="utf-8-sig"))
            for src in cfg.get("provider_sources", []):
                if isinstance(src, dict) and src.get("id") == target_id and src.get("enable", True):
                    base = str(src.get("api_base") or "").rstrip("/")
                    keys = src.get("key") or []
                    key = str(keys[0]).strip() if isinstance(keys, list) and keys else str(keys).strip()
                    proxy = str(src.get("proxy") or "").strip()
                    if base and key:
                        return base, key, proxy
        except Exception as e:
            logger.warning(f"[XiaoyuSoup] 读取 API 凭据失败: {e}")
        return None

    async def _call_llm_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model_key: str = "judge_model",
        temperature: float = 0.25,
        timeout_sec: int = 40,
        disable_thinking: bool = True,
        retries: int = 1,
    ) -> dict[str, Any]:
        creds = self._get_api_creds()
        if not creds:
            raise RuntimeError("未找到可用的 API 凭据（请检查 provider_source_id 配置）")
        api_base, api_key, proxy = creds
        model = str(self._cfg(model_key, "qwen3.7-flash") or "qwen3.7-flash").strip()
        url = f"{api_base}/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": 900,
        }
        if disable_thinking and model.lower().startswith("qwen"):
            payload["enable_thinking"] = False
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(retries + 1):
            try:
                timeout = aiohttp.ClientTimeout(total=timeout_sec)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    kwargs: dict[str, Any] = {"headers": headers, "json": payload}
                    if proxy:
                        kwargs["proxy"] = proxy
                    async with session.post(url, **kwargs) as resp:
                        raw = await resp.text()
                        if resp.status >= 400:
                            raise RuntimeError(f"LLM API HTTP {resp.status}: {raw[:200]}")
                        data = json.loads(raw)
                        content = (
                            data.get("choices", [{}])[0]
                            .get("message", {})
                            .get("content", "")
                        )
                        parsed = _extract_json(content)
                        if not parsed:
                            raise RuntimeError(f"LLM 未返回合法 JSON: {content[:180]}")
                        return parsed
            except (asyncio.TimeoutError, aiohttp.ClientError, RuntimeError) as e:
                last_err = e
                if attempt < retries:
                    logger.warning(
                        f"[XiaoyuSoup] LLM 调用重试 ({attempt + 1}/{retries}): {type(e).__name__}: {e!r}"
                    )
                    await asyncio.sleep(0.5)
                    continue
                raise
        raise last_err or RuntimeError("未知 LLM 调用异常")

    def _get_active_game(self, s_key: str) -> dict[str, Any] | None:
        game = self._state["active_games"].get(s_key)
        if not isinstance(game, dict):
            return None
        expire_min = int(self._cfg("auto_expire_minutes", 60) or 60)
        if expire_min > 0:
            last_ts = float(game.get("last_active_ts", game.get("started_ts", 0)) or 0)
            if time.time() - last_ts > expire_min * 60:
                self._state["active_games"].pop(s_key, None)
                self._save_state()
                return None
        return game

    def _pick_builtin_puzzle(self, s_key: str, category: str | None) -> dict[str, Any]:
        played = set(self._state["played_ids"].get(s_key, []))
        if category == "精选":
            pool = BUILTIN_PUZZLES
        elif category in ("清汤", "红汤", "脑洞"):
            pool = [p for p in self._puzzles if p["category"] == category]
        else:
            pool = self._puzzles
        unplayed = [p for p in pool if p["id"] not in played]
        if not unplayed:
            cat_ids = {p["id"] for p in pool}
            self._state["played_ids"][s_key] = [pid for pid in played if pid not in cat_ids]
            unplayed = pool
        chosen = random.choice(unplayed)
        self._state["played_ids"].setdefault(s_key, []).append(chosen["id"])
        return dict(chosen)

    async def _generate_ai_puzzle(self, category_hint: str | None = None) -> dict[str, Any]:
        cat = category_hint if category_hint in ("清汤", "红汤", "脑洞") else random.choice(["清汤", "红汤", "脑洞"])
        sys_p = (
            "你是资深海龟汤（情境推理游戏）原创出题大师。请创作一道逻辑完全自洽、反转巧妙、"
            "绝无常识漏洞、适合朋友 QQ 群多人文字推理的中文海龟汤（不要血腥恶俗或违法内容）。\n"
            "必须严格输出单个 JSON 对象，不要有任何多余解释文字：\n"
            "{\n"
            '  "title": "4-10字有吸引力的标题",\n'
            f'  "category": "{cat}",\n'
            '  "difficulty": "简单" 或 "普通" 或 "困难",\n'
            '  "surface": "50-120字的汤面，制造悬念，不泄露核心诡计",\n'
            '  "solution": "80-200字的完整汤底，彻底解释汤面中每一个反常点",\n'
            '  "key_facts": ["核心真相要点1", "核心真相要点2", "核心真相要点3"],\n'
            '  "hints": ["很隐晦的提示1", "中等方向的提示2", "较明显的临门一脚提示3"]\n'
            "}"
        )
        user_p = f"请原创一道「{cat}」口味的高质量海龟汤，避免使用烂大街的「喝海龟汤自杀」「矮子坐电梯」「沙漠半根火柴」「吃姜饼屋」等老梗。"
        data = await self._call_llm_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            model_key="create_model",
            temperature=0.85,
            timeout_sec=50,
            disable_thinking=False,
        )
        for req_k in ("title", "surface", "solution"):
            if not str(data.get(req_k) or "").strip():
                raise RuntimeError(f"AI 出题缺少字段: {req_k}")
        key_facts = [str(x).strip() for x in (data.get("key_facts") or []) if str(x).strip()]
        hints = [str(x).strip() for x in (data.get("hints") or []) if str(x).strip()]
        return {
            "id": f"ai_{int(time.time())}_{random.randint(100, 999)}",
            "title": str(data["title"]).strip()[:20],
            "category": str(data.get("category") or cat).strip(),
            "difficulty": str(data.get("difficulty") or "普通").strip(),
            "surface": str(data["surface"]).strip(),
            "solution": str(data["solution"]).strip(),
            "key_facts": key_facts or [str(data["solution"]).strip()[:60]],
            "hints": hints[:3],
            "source": "AI现编",
        }

    async def _enrich_custom_puzzle(self, title: str, surface: str, solution: str, author_name: str) -> dict[str, Any]:
        """Extract key_facts and 3 hints from a player-submitted soup."""
        key_facts: list[str] = []
        hints: list[str] = []
        try:
            sys_p = (
                "你是海龟汤出题助手。根据用户提供的汤面和汤底，提炼 3 条核心推理要点（key_facts）"
                "以及 3 条从隐晦到明显的渐进提示（hints，绝对不能直接剧透完整汤底）。"
                '只输出 JSON：{"title":"简短标题","key_facts":[...],"hints":[...]}'
            )
            data = await self._call_llm_json(
                system_prompt=sys_p,
                user_prompt=f"标题：{title or '未命名'}\n汤面：{surface}\n汤底：{solution}",
                model_key="judge_model",
                temperature=0.3,
                timeout_sec=25,
            )
            if not title and str(data.get("title") or "").strip():
                title = str(data["title"]).strip()[:18]
            key_facts = [str(x).strip() for x in (data.get("key_facts") or []) if str(x).strip()]
            hints = [str(x).strip() for x in (data.get("hints") or []) if str(x).strip()]
        except Exception as e:
            logger.warning(f"[XiaoyuSoup] 自动提炼投稿汤提示失败，使用兜底: {e}")

        return {
            "id": f"custom_{int(time.time())}",
            "title": title or "神秘投稿汤",
            "category": "投稿汤",
            "difficulty": "自定义",
            "surface": surface,
            "solution": solution,
            "key_facts": key_facts or [solution[:80]],
            "hints": hints[:3],
            "author": author_name,
        }

    async def _judge_question(self, game: dict[str, Any], asker_name: str, question: str) -> dict[str, Any]:
        puzzle = game["puzzle"]
        recent_qa = game.get("history", [])[-8:]
        qa_text = "\n".join(
            f"- {item['asker']}问：{item['q']} -> {item['verdict']}" for item in recent_qa
        ) or "（暂无历史问答）"
        sys_p = (
            "你是 QQ 群海龟汤游戏主持人「夕小语」（20岁、活泼俏皮但靠谱的二次元妹妹）。\n"
            "【绝对铁律】\n"
            "1. 严格对照【汤底】客观判定玩家的是非提问，verdict 只能是以下 5 个英文值之一：\n"
            '   - "yes"（完全符合汤底事实）\n'
            '   - "no"（与汤底矛盾或不是原因）\n'
            '   - "irrelevant"（对还原真相无关紧要，或汤底未限定且不影响推理）\n'
            '   - "partial"（猜对了一半/方向很接近，但细节不完全准确）\n'
            '   - "compound"（玩家一次塞了多个独立问题无法用单个是/否回答）\n'
            "2. comment 是夕小语的简短主持反应（最多 22 个字，口语自然俏皮），**严禁剧透任何玩家还没问出来的汤底细节、名词、身份或动机**！\n"
            "3. 如果玩家这句话本身其实已经直接猜出了全部核心真相（覆盖了全部 key_facts；若 key_facts 为空则覆盖了完整汤底的核心因果），把 solved 设为 true，否则设为 false。\n"
            "4. 若 verdict 为 yes 或 partial，用一句不超过 18 字的短语总结本轮确认的线索填进 clue（绝不超出玩家已问范围）；否则 clue 留空。\n"
            "只输出合法 JSON：\n"
            '{"verdict":"yes|no|irrelevant|partial|compound","comment":"夕小语短评","clue":"精简线索或空串","solved":false}'
        )
        user_p = (
            f"【汤面】{puzzle['surface']}\n"
            f"【汤底（绝密，禁止泄露）】{puzzle['solution']}\n"
            f"【核心真相要点】{json.dumps(puzzle.get('key_facts', []), ensure_ascii=False)}\n"
            f"【近期问答】\n{qa_text}\n\n"
            f"【本轮玩家 {asker_name} 的提问】{question}"
        )
        data = await self._call_llm_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            model_key="judge_model",
            temperature=0.2,
            timeout_sec=40,
            disable_thinking=True,
        )
        verdict = str(data.get("verdict") or "irrelevant").strip().lower()
        if verdict not in VERDICT_BADGES:
            verdict = "irrelevant"
        return {
            "verdict": verdict,
            "comment": str(data.get("comment") or "").strip()[:40],
            "clue": str(data.get("clue") or "").strip()[:30],
            "solved": bool(data.get("solved", False)),
        }

    async def _judge_guess(self, game: dict[str, Any], guesser_name: str, guess_text: str) -> dict[str, Any]:
        puzzle = game["puzzle"]
        sys_p = (
            "你是 QQ 群海龟汤游戏主持人「夕小语」，现在需要验收玩家的【完整真相推理】。\n"
            "请对照【汤底】与【核心真相要点】评估玩家的还原度：\n"
            "1. progress：0 到 100 的整数，表示还原百分比。\n"
            "2. solved：布尔值。只要玩家已经说中核心诡计与全部关键因果（通常 progress >= 80，无需逐字一致），就判 true！\n"
            "3. feedback：夕小语的点评（25-60 字，自然俏皮）：\n"
            "   - 若 solved=true：热情夸夸他猜中了；\n"
            "   - 若 solved=false：肯定他猜对的方向，委婉指出还差哪一块方向没拼上，**严禁直接说出未猜出的汤底答案**！\n"
            '只输出 JSON：{"solved": false, "progress": 45, "feedback": "..."}'
        )
        user_p = (
            f"【汤面】{puzzle['surface']}\n"
            f"【汤底】{puzzle['solution']}\n"
            f"【核心真相要点】{json.dumps(puzzle.get('key_facts', []), ensure_ascii=False)}\n\n"
            f"【玩家 {guesser_name} 的完整推理】{guess_text}"
        )
        data = await self._call_llm_json(
            system_prompt=sys_p,
            user_prompt=user_p,
            model_key="judge_model",
            temperature=0.2,
            timeout_sec=40,
            disable_thinking=True,
        )
        progress = int(max(0, min(100, int(data.get("progress", 0) or 0))))
        solved = bool(data.get("solved", False)) or progress >= 85
        return {
            "solved": solved,
            "progress": progress,
            "feedback": str(data.get("feedback") or "").strip()[:120],
        }

    def _record_question(self, s_key: str, user_id: str, user_name: str) -> None:
        board = self._state["leaderboard"].setdefault(s_key, {})
        rec = board.setdefault(user_id, {"name": user_name, "wins": 0, "questions": 0})
        rec["name"] = user_name or rec["name"]
        rec["questions"] = int(rec.get("questions", 0)) + 1

    def _record_win(self, s_key: str, user_id: str, user_name: str) -> None:
        board = self._state["leaderboard"].setdefault(s_key, {})
        rec = board.setdefault(user_id, {"name": user_name, "wins": 0, "questions": 0})
        rec["name"] = user_name or rec["name"]
        rec["wins"] = int(rec.get("wins", 0)) + 1

    def _format_opening(self, puzzle: dict[str, Any], is_custom: bool = False) -> str:
        tag = f"【{puzzle['category']} · {puzzle['difficulty']}】"
        src = "（神秘汤主匿名投稿）" if is_custom else ("（夕小语 AI 现编）" if puzzle.get("source") == "AI现编" else "")
        return (
            f"🥣 海龟汤开锅啦！{tag}{src}\n"
            f"《{puzzle['title']}》\n"
            f"━━━━━━━━━━━━━━\n"
            f"{puzzle['surface']}\n"
            f"━━━━━━━━━━━━━━\n"
            f"怎么玩：@我 直接问「是/否」问题（或发「问 问题」）；想还原真相发「猜 你的推理」；卡壳了发「提示」或「线索」~"
        )

    def _format_reveal(self, game: dict[str, Any], winner_name: str | None = None, extra_comment: str = "") -> str:
        puzzle = game["puzzle"]
        q_cnt = len(game.get("history", []))
        h_cnt = int(game.get("hints_used", 0))
        header = (
            f"🎉 恭喜 {winner_name} 成功喝干这锅汤！！"
            if winner_name
            else "🍲 本局海龟汤已揭晓！"
        )
        lines = [header]
        if extra_comment:
            lines.append(extra_comment)
        lines.extend([
            f"━━━━━━━━━━━━━━",
            f"《{puzzle['title']}》【{puzzle['category']}】",
            f"【汤底真相】\n{puzzle['solution']}",
            f"━━━━━━━━━━━━━━",
            f"本局统计：共提问 {q_cnt} 次，使用提示 {h_cnt} 次。想再来一锅直接发「开汤」哦~",
        ])
        return "\n".join(lines)

    def _format_clues(self, game: dict[str, Any]) -> str:
        puzzle = game["puzzle"]
        clues = game.get("clues", [])
        q_cnt = len(game.get("history", []))
        lines = [f"📝《{puzzle['title']}》线索板（已问 {q_cnt} 轮）"]
        if not clues:
            lines.append("目前还没有问出有效的「是 / 接近」线索，继续加油刨根问底呀~")
        else:
            for idx, c in enumerate(clues[-15:], 1):
                lines.append(f"{idx}. {c}")
        return "\n".join(lines)

    def _format_leaderboard(self, s_key: str) -> str:
        board = self._state["leaderboard"].get(s_key, {})
        if not board:
            return "🏆 本群还没有喝汤记录呢，快发「开汤」来开第一锅吧！"
        ranked = sorted(
            board.values(),
            key=lambda r: (int(r.get("wins", 0)), int(r.get("questions", 0))),
            reverse=True,
        )[:10]
        medals = ["🥇", "🥈", "🥉"]
        lines = ["🏆 本群海龟汤「汤王榜」"]
        for i, rec in enumerate(ranked):
            badge = medals[i] if i < 3 else f"{i+1}."
            lines.append(f"{badge} {rec['name']} —— 猜中 {rec['wins']} 局｜累计提问 {rec['questions']} 次")
        return "\n".join(lines)

    async def _handle_private_submit(self, event: AstrMessageEvent, text: str):
        """Handle player-submitted custom soup in private chat -> launch in target group."""
        m = _SUBMIT_CMD_RE.match(text)
        if not m:
            return None
        group_id = (m.group(1) or str(self._cfg("default_group_id", "") or "")).strip()
        body = (m.group(2) or "").strip()
        if not body:
            return (
                "🍲 神秘汤主投稿格式：\n"
                f"出汤 {group_id or '群号'}\n"
                "标题：可选标题\n"
                "汤面：这里写发给群友看的悬念故事\n"
                "汤底：这里写完整真相（我替你绝对保密，并在群里当主持人！）"
            )
        title_m = re.search(r"标题[：:]\s*(.+)", body)
        surf_m = re.search(r"汤面[：:]\s*([\s\S]+?)(?=\n\s*汤底[：:]|$)", body)
        sol_m = re.search(r"汤底[：:]\s*([\s\S]+)$", body)
        if not surf_m or not sol_m:
            return "欸格式差一点点哦~ 需要同时包含「汤面：...」和「汤底：...」两行，我才能帮你在群里主持！"
        if not group_id:
            return "请在「出汤」后面写上目标群号，例如：出汤 123456789"

        title = title_m.group(1).strip() if title_m else ""
        surface = surf_m.group(1).strip()
        solution = sol_m.group(1).strip()
        author_name = str(event.get_sender_name() or event.get_sender_id())

        target_key = f"group:{group_id}"
        if self._get_active_game(target_key):
            return f"群 {group_id} 现在还有一锅海龟汤正在进行中，等那局结束或揭晓后再投稿吧~"

        puzzle = await self._enrich_custom_puzzle(title, surface, solution, author_name)
        game = {
            "puzzle": puzzle,
            "started_ts": time.time(),
            "last_active_ts": time.time(),
            "hints_used": 0,
            "history": [],
            "clues": [],
        }
        self._state["active_games"][target_key] = game
        self._save_state()

        platform_id = str(event.unified_msg_origin or "snowluma_onebot").split(":")[0]
        target_umo = f"{platform_id}:GroupMessage:{group_id}"
        opening = self._format_opening(puzzle, is_custom=True)
        try:
            await self.context.send_message(target_umo, MessageChain([Plain(opening)]))
            return f"收到啦！已经帮你把《{puzzle['title']}》端到群 {group_id} 开锅啦，汤底我死死捂住绝不剧透~"
        except Exception as e:
            self._state["active_games"].pop(target_key, None)
            self._save_state()
            logger.error(f"[XiaoyuSoup] 私聊出汤投递群 {group_id} 失败: {e}")
            return f"呜哇，往群 {group_id} 发开锅消息失败了：{e}"

    @filter.event_message_type(filter.EventMessageType.ALL, priority=120)
    async def on_message(self, event: AstrMessageEvent):
        if not self._cfg("enabled", True):
            return
        if event.is_private_chat() and not self._cfg("allow_in_private", True):
            return

        raw_text = _clean_text(event)
        if not raw_text:
            return

        is_private = event.is_private_chat()
        is_at = is_private or _is_at_bot(event)
        s_key = _session_key(event)

        # 1. Private custom soup submission (出汤)
        if is_private and _SUBMIT_CMD_RE.match(raw_text):
            event.stop_event()
            reply = await self._handle_private_submit(event, raw_text)
            if reply:
                yield event.plain_result(reply)
            return

        # 2. Global info commands (Help / Leaderboard)
        if raw_text in ("海龟汤帮助", "/海龟汤帮助", "海龟汤规则"):
            event.stop_event()
            yield event.plain_result(_HELP_TEXT)
            return
        if raw_text in ("汤王榜", "/汤王榜", "海龟汤排行", "/海龟汤排行"):
            event.stop_event()
            yield event.plain_result(self._format_leaderboard(s_key))
            return

        # 3. Start a new game
        start_m = _START_CMD_RE.match(raw_text)
        if start_m:
            # In group chat, allow "@夕小语 开汤..." OR "/开汤..." OR exact "开汤..."
            if not is_at and not raw_text.startswith(("/", "开汤", "开一锅汤")):
                return
            event.stop_event()
            async with self._lock_for(s_key):
                existing = self._get_active_game(s_key)
                if existing:
                    p = existing["puzzle"]
                    yield event.plain_result(
                        f"锅里还有一碗《{p['title']}》没喝完呢！\n"
                        f"发「汤面」重看题目，或者发「揭晓」结束这局再开新锅~"
                    )
                    return
                mode_arg = (start_m.group(1) or start_m.group(2) or "").strip()
                try:
                    if mode_arg.lower() in ("ai", "现编", "原创"):
                        yield event.plain_result("等我两秒，现给你熬一锅全新的原创海龟汤…🥣")
                        puzzle = await self._generate_ai_puzzle()
                    else:
                        cat = mode_arg if mode_arg in ("清汤", "红汤", "脑洞", "精选") else None
                        puzzle = self._pick_builtin_puzzle(s_key, cat)
                except Exception as e:
                    logger.error(f"[XiaoyuSoup] 开汤失败: {e}")
                    yield event.plain_result(f"哎呀炖汤翻车了（{e}），直接发「开汤」先从内置题库抽一题吧~")
                    return

                self._state["active_games"][s_key] = {
                    "puzzle": puzzle,
                    "started_ts": time.time(),
                    "last_active_ts": time.time(),
                    "hints_used": 0,
                    "history": [],
                    "clues": [],
                }
                self._save_state()
                yield event.plain_result(self._format_opening(puzzle))
            return

        # 4. Active game interactions
        game = self._get_active_game(s_key)
        if not game:
            return

        # Never swallow other plugins' slash commands (e.g. /说, /provider, /reset)
        if raw_text.startswith("/"):
            return

        # 4a. View surface
        if raw_text in ("汤面", "查看汤面", "看汤面"):
            event.stop_event()
            p = game["puzzle"]
            q_cnt = len(game.get("history", []))
            h_cnt = int(game.get("hints_used", 0))
            yield _quote_result(
                event,
                f"🥣《{p['title']}》【{p['category']} · {p['difficulty']}】\n"
                f"{p['surface']}\n"
                f"（已提问 {q_cnt} 次｜已用提示 {h_cnt}/{self._cfg('max_hints', 3)} 次）",
            )
            return

        # 4b. View clues
        if raw_text in ("线索", "复盘", "看线索", "线索板"):
            event.stop_event()
            yield _quote_result(event, self._format_clues(game))
            return

        # 4c. Hint
        if raw_text in ("提示", "给个提示", "求提示", "来个提示"):
            event.stop_event()
            async with self._lock_for(s_key):
                game = self._get_active_game(s_key)
                if not game:
                    return
                max_hints = int(self._cfg("max_hints", 3) or 3)
                used = int(game.get("hints_used", 0))
                if used >= max_hints:
                    yield _quote_result(
                        event,
                        f"提示已经给完啦（{used}/{max_hints}）！实在猜不出来可以发「揭晓」看汤底哦~",
                    )
                    return
                hints = game["puzzle"].get("hints") or []
                given_hints = game.setdefault("given_hints", [])
                if used < len(hints):
                    hint_text = hints[used]
                else:
                    level_desc = (
                        "第1级（非常隐晦，只点出一个容易被忽略的思考维度）"
                        if used == 0
                        else ("第2级（中等提示，给出较明确的方向线索）" if used == 1 else "第3级（临门一脚提示，把最关键的切入点说清楚但仍留出最后一步给玩家自己猜）")
                    )
                    try:
                        res = await self._call_llm_json(
                            system_prompt=(
                                f'你是海龟汤主持人夕小语，请给一句不超过40字的{level_desc}，'
                                '不要重复已给过的提示，也绝不能直接剧透完整汤底。只输出JSON：{"hint":"..."}'
                            ),
                            user_prompt=(
                                f"汤面：{game['puzzle']['surface']}\n"
                                f"汤底：{game['puzzle']['solution']}\n"
                                f"已确认线索：{game.get('clues', [])}\n"
                                f"已给过的提示：{given_hints}"
                            ),
                            model_key="judge_model",
                            temperature=0.4,
                            timeout_sec=35,
                            disable_thinking=True,
                        )
                        hint_text = str(res.get("hint") or "试着重新审视汤面里最反常的那个细节~").strip()
                    except Exception as e:
                        logger.warning(f"[XiaoyuSoup] 动态提示生成异常: {type(e).__name__}: {e!r}")
                        hint_text = "试着跳出常规思维，盯紧汤面里最反常的那个细节！"
                given_hints.append(hint_text)
                game["hints_used"] = used + 1
                game["last_active_ts"] = time.time()
                self._save_state()
                yield _quote_result(event, f"💡 提示 {used + 1}/{max_hints}：{hint_text}")
            return

        # 4d. Reveal / End
        if raw_text in ("揭晓", "看汤底", "汤底", "结束海龟汤", "结束游戏", "不玩了", "投降"):
            event.stop_event()
            async with self._lock_for(s_key):
                game = self._get_active_game(s_key)
                if not game:
                    return
                self._state["active_games"].pop(s_key, None)
                self._save_state()
                yield _quote_result(event, self._format_reveal(game))
            return

        # 4e. Full guess (猜 ...) — run LLM judge outside lock so concurrent players don't block each other
        guess_m = _GUESS_RE.match(raw_text)
        if guess_m:
            event.stop_event()
            guess_content = guess_m.group(1).strip()
            user_id = str(event.get_sender_id())
            user_name = str(event.get_sender_name() or user_id)
            snap_puzzle_id = game["puzzle"]["id"]
            snap_game = {"puzzle": dict(game["puzzle"])}
            try:
                verdict = await self._judge_guess(snap_game, user_name, guess_content)
            except Exception as e:
                logger.error(f"[XiaoyuSoup] 推理裁判异常: {type(e).__name__}: {e!r}")
                yield _quote_result(event, "唔，裁判大脑刚刚卡壳了一下，再发一次试试~")
                return
            async with self._lock_for(s_key):
                cur_game = self._get_active_game(s_key)
                if not cur_game or cur_game["puzzle"]["id"] != snap_puzzle_id:
                    return
                cur_game["last_active_ts"] = time.time()
                if verdict["solved"]:
                    self._record_win(s_key, user_id, user_name)
                    self._state["active_games"].pop(s_key, None)
                    self._save_state()
                    yield _quote_result(
                        event,
                        self._format_reveal(cur_game, winner_name=user_name, extra_comment=verdict["feedback"]),
                    )
                else:
                    self._save_state()
                    yield _quote_result(
                        event,
                        f"🔍 推理还原度：{verdict['progress']}%\n{verdict['feedback']}",
                    )
            return

        # 4f. Yes/No question (either "问 ..." OR "@夕小语 <question>")
        question_text = ""
        ask_m = _ASK_RE.match(raw_text)
        if ask_m:
            question_text = ask_m.group(1).strip()
        elif is_at:
            question_text = raw_text

        if not question_text:
            return

        event.stop_event()
        user_id = str(event.get_sender_id())
        user_name = str(event.get_sender_name() or user_id)

        async with self._lock_for(s_key):
            cur_game = self._get_active_game(s_key)
            if not cur_game:
                return
            max_q = int(self._cfg("max_questions", 40) or 0)
            if max_q > 0 and len(cur_game.get("history", [])) >= max_q:
                self._state["active_games"].pop(s_key, None)
                self._save_state()
                yield _quote_result(
                    event,
                    f"⏰ 已经问满 {max_q} 轮啦，这锅汤自动收锅揭晓！\n\n" + self._format_reveal(cur_game),
                )
                return
            snap_puzzle_id = cur_game["puzzle"]["id"]
            snap_game = {
                "puzzle": dict(cur_game["puzzle"]),
                "history": list(cur_game.get("history", [])[-8:]),
            }

        try:
            res = await self._judge_question(snap_game, user_name, question_text)
        except Exception as e:
            logger.error(f"[XiaoyuSoup] 问答裁判异常: {type(e).__name__}: {e!r}")
            yield _quote_result(event, "唔，刚刚走神没听清，再问我一次呀~")
            return

        async with self._lock_for(s_key):
            cur_game = self._get_active_game(s_key)
            if not cur_game or cur_game["puzzle"]["id"] != snap_puzzle_id:
                return
            badge = VERDICT_BADGES[res["verdict"]]
            cur_game["last_active_ts"] = time.time()
            cur_game.setdefault("history", []).append({
                "asker": user_name,
                "q": question_text[:100],
                "verdict": badge,
            })
            self._record_question(s_key, user_id, user_name)

            if res["verdict"] in ("yes", "partial") and res["clue"]:
                clue_line = f"[{badge}] {res['clue']}"
                if clue_line not in cur_game.setdefault("clues", []):
                    cur_game["clues"].append(clue_line)

            if res["solved"]:
                self._record_win(s_key, user_id, user_name)
                self._state["active_games"].pop(s_key, None)
                self._save_state()
                yield _quote_result(
                    event,
                    self._format_reveal(cur_game, winner_name=user_name, extra_comment=res["comment"]),
                )
                return

            self._save_state()
            q_num = len(cur_game["history"])
            reply = f"{badge}"
            if res["comment"]:
                reply += f"｜{res['comment']}"
            if max_q > 0 and q_num >= max_q - 5:
                reply += f"\n（剩余提问次数：{max_q - q_num}）"
            yield _quote_result(event, reply)
