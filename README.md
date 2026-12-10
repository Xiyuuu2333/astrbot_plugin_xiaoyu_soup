# AstrBot Turtle Soup Host Plugin | 夕小语群聊文字海龟汤插件

**English** | [中文](#中文说明)

A multiplayer QQ group text-based Lateral Thinking Puzzle (**Turtle Soup / 海龟汤**) host plugin for AstrBot, featuring a 214-puzzle deduplicated bank, AI original puzzle generation, private-chat anonymous puzzle submission, clue board, and group leaderboard.

### ✨ Key Features
- **214 Built-in Puzzles**: Curated & deduplicated bank across `清汤` (light), `红汤` (thriller), `脑洞` (creative), and `精选` (featured).
- **AI Original Puzzles**: Say `开汤 AI` to generate a brand-new, self-consistent puzzle on the fly.
- **Anonymous Mystery Host**: DM the bot with `出汤` to submit your own surface + solution, and the bot will host it anonymously in your group chat.
- **Natural Language Triggering & High Priority (`priority=120`)**: Recognizes natural phrases (`开汤`, `来道海龟汤`, `开把海龟汤玩玩`, `来个红汤海龟汤`, etc.) and intercepts cleanly before main chat LLM to prevent overlapping games.
- **Smart Judge + Clue Board + Leaderboard**: Strict Yes / No / Irrelevant / Partial verdicts, progressive hints (up to 3), clue board (`线索`), and per-group leaderboard (`汤王榜`).

---

<a id="中文说明"></a>
## 中文说明

让机器人亲自担任主持人的 QQ 群多人文字**海龟汤（情境推理）**插件，内置 214 道去重题库、AI 现场原创出汤、私聊投稿匿名代主持、线索板与汤王榜。

### ✨ 核心玩法
- **开局**：`@机器人 来道海龟汤` / `开把海龟汤玩玩` / `开汤 红汤` / `开汤 AI`（现场原创一锅新汤）。
- **提问与推理**：`@机器人 + 是/否问题` 或 `问 <问题>`；发送 `猜 <你的推理>` 提交完整真相，猜中自动结算上榜。
- **辅助指令**：`汤面`（重看题目）、`线索`（已确认线索板）、`提示`（渐进提示，每局最多 3 次）、`揭晓`（看汤底结束本局）、`汤王榜`（群排行榜）。
- **隐藏玩法（神秘汤主）**：私聊发送 `出汤`，把自备汤面与汤底交给机器人，由它在群里匿名代主持。
- **防冲突拦截**：监听优先级 `priority=120`，命中开局/提问指令后直接截断事件，避免与主模型闲聊重叠出题。

## 📄 License
MIT License
