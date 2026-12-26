# drama-forge

> **只負責寫劇本？** 只要讀下面的「[編劇看這裡](#編劇看這裡)」，其他都可以跳過。

模仿 [Flova](https://flova.ai/docs/en/How_Flova_Works) 的 agent 式 AI 短劇製作流程，
為「金魚AI短劇大獎賽」的直式短劇（9:16、1080×1920、24 fps、燒錄繁中字幕、每集 81–99 秒）設計。

**劇本 → 分鏡 JSON → 角色／場景參考庫 → 逐鏡頭生成（檢查能不能做並估價，失敗就停下）→ 審片選版 → TTS 配音與字幕 → ffmpeg 組片 → 規格檢查 → 過程檔封存**

- 純 Python 標準函式庫 + ffmpeg，沒有金鑰也能用離線 mock 跑完整集。
- 供應商是可替換的 adapter：Gemini Omni Flash 1.2（Gemini API）、Seedance 2.0／2.5／2.6（fal.ai）、
  Google Flow（工作卡交接給瀏覽器 agent）、Gemini TTS、ElevenLabs。
- 自動審片：長度、9:16、黑畫面、鏡頭內跳切擋下並重生；畫面定格會提醒。
- 鏡頭接續：分鏡填 `continue_from`，自動取上一鏡剪點那一格當首影格，動作與光線接得上。
- `validate` 會提醒：參考圖缺檔、超過 Omni／Flow 每角色 3 張或 2 個角色的上限、禁用品牌字、特寫卻用配音（嘴不會動）。
- 預算上限：`project.json` 的 `budget_usd` 會在下一次生成會超過時直接停下，不會多花。
- 每次生成都寫進 `log/ledger.jsonl` 與 `log/prompt_log.csv`（含 sha256、估計費用、是否採用），
  比賽要求交過程檔時直接 `archive`。

## 編劇看這裡

你只要寫故事、角色和台詞。秒數、鏡位、分鏡和生成都由製作處理，不用安裝程式，也不用下載這個專案。

**只要用到兩個檔案：**

1. [templates/script-writer.md](templates/script-writer.md)：劇本格式。開頭的「寫之前先看」是比賽限制，最後有範例。
2. [templates/writer-claude-prompt.md](templates/writer-claude-prompt.md)：貼給 Claude 的提示詞。

**怎麼做：**

1. 開一個新的 Claude 對話，附上 `script-writer.md`，貼上提示詞。
2. 回答 Claude 的問題。腦中有畫面就講出來；沒寫到的地方，製作會自己決定。
3. 把 Claude 整理好的劇本和參考圖交給製作。已經有寫好的劇本，也可以直接交原稿。
4. 生成影片前，製作會給你看定裝圖、場景圖和分鏡頁。人物、場景或劇情不對，請在這時候說，改起來最省。

會用 Claude Code 的話，也可以下載整個專案，在資料夾裡說「用 short-drama-write 幫我寫劇本」。寫出來的格式一樣，還能用 `short-drama-review` 先審一次。

## 整體流程與分工

```text
編劇                          製作（你＋agent）
想法 ─問答→ 劇本 ─審劇本→ 分鏡表 ─import→ 定裝圖、場景圖 ─確認→ 逐鏡生成 ─審片→ 剪輯、字幕 → 規格檢查 → 封存
```

| 步驟 | 誰做 | 用什麼 | 得到什麼 |
|---|---|---|---|
| 1. 寫劇本 | 編劇 | [script-writer.md](templates/script-writer.md)，搭配 [writer-claude-prompt.md](templates/writer-claude-prompt.md) 或 `short-drama-write` | 故事、角色、每場要拍到的畫面和台詞 |
| 2. 審劇本 | agent，最好另開對話 | `short-drama-review` | 劇情漏洞、拍不出來的句子、違規內容 |
| 3. 拆分鏡 | agent | [script-template.md](templates/script-template.md)，寫法照 [script-example.md](templates/script-example.md) | 每鏡秒數、鏡位、動作、台詞 |
| 4. 建立專案 | agent | `import` | 專案資料夾；秒數或台詞超過會列出是哪一鏡 |
| 5. 確認 | 編劇＋製作 | `refs`、`board` | 定裝圖、場景圖和分鏡頁。**這一步確認後才生成影片** |
| 6. 生成 | agent | `gen`，Flow、Seedance 或 Gemini 擇一 | 每鏡一個以上的版本，自動擋掉黑畫面、跳切、太短 |
| 7. 審片 | agent＋人 | [video-review.md](skills/video-review.md) | 假字、臉、服裝、台詞、口型的問題和要重生的鏡頭 |
| 8. 剪輯 | agent | `build` | 1080×1920、24 fps、燒錄字幕的成片，並檢查規格 |
| 9. 封存 | agent | `ledger`、`archive` | 比賽可能會要的提示詞與過程檔 |

## 怎麼開始

**編劇**：見最上面的「[編劇看這裡](#編劇看這裡)」。

**製作**：在這個資料夾開 Claude Code，把劇本給它，例如：

> 用 short-drama-review 審這份劇本，沒有必修問題就轉成 script-template.md 的分鏡表給我看。

確認分鏡後：

```bash
python -m dramaforge import myshow 分鏡.md   # 建立專案；資料夾裡已有專案時不會覆蓋
python -m dramaforge next myshow             # 告訴你下一步做什麼，做完一步再跑一次
```

想先看成果格式，可以直接匯入範例：`python -m dramaforge import tryit templates/script-example.md`（19 鏡、86 秒）。

## Skill

在這個資料夾開 Claude Code 會自動載入 `.claude/skills/`，用講的或輸入 `/short-drama-write` 都可以。

| Skill | 什麼時候用 | 效果 |
|---|---|---|
| [short-drama-write](.claude/skills/short-drama-write/SKILL.md) | 寫劇本、改對白、整理原稿 | 把模糊的想法問成看得到的畫面，並符合比賽的長度與內容限制 |
| [short-drama-review](.claude/skills/short-drama-review/SKILL.md) | 審劇本、分鏡、片段或成片 | 只列問題，並指出該退回哪一步修，不會自己改稿 |

`skills/` 是製作時 agent 要照著做的文件，不會自動載入，由 `AGENTS.md` 指引使用：

| 文件 | 用途 |
|---|---|
| [character-sheets.md](skills/character-sheets.md) | 角色定裝圖 |
| [shot-prompts.md](skills/shot-prompts.md) | 每一鏡的 prompt 寫法 |
| [review-checklist.md](skills/review-checklist.md) | 逐鏡檢查清單 |
| [video-review.md](skills/video-review.md) | 機器、影格、影音三關審片 |

兩個短劇 skill 改編自 [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)（MIT，授權聲明在各自的 `LICENSE`）。

## 目前做得到與做不到的

- **做得到**：劇本匯入、分鏡頁、Flow 點數估算、Flow 工作卡與收件、機器審片、字幕、剪輯、規格檢查、過程檔。除了 `archive`，其他都有自動測試，測試用的是離線假影片。
- **還沒用真金鑰試過**：Seedance 和 Gemini。
- **還沒自動化**：假字、臉、台詞和口型要照文件看片。
- **還沒做**：畫面文字的排版鏡頭。匯入時會標記這些鏡頭，但 `gen` 會停在那裡，要先手動做。
- **中文字**：影片模型常把中文寫錯。看得懂才行的字請做成獨立鏡頭，背景則留白或先排好圖再生成，做法見 [docs/08-contest-strategy.md](docs/08-contest-strategy.md)。

## 完整指令（預設：Google Flow 網頁 + Google AI Pro 額度）

```bash
# 需求：Python 3.10+、ffmpeg（含 libass、libx264）、中文字型（建議 Noto Sans TC）
cp -r examples/demo myshow                    # 用示範專案試；自己的劇本改用上面的 import
python -m dramaforge validate myshow
python -m dramaforge refs myshow               # 產生定裝圖工作卡
python -m dramaforge flow myshow               # 寫出 handoff/BATCH.md 與 handoff/AGENT_PROMPT.md
#   → 你或瀏覽器 agent 照 BATCH.md 在 Flow 生成、直接下載（不用改檔名）
python -m dramaforge flow myshow ingest --from ~/Downloads
python -m dramaforge refs myshow               # 收進定裝圖
python -m dramaforge fit myshow -e 1 --apply   # 依配音長度調整鏡頭秒數
python -m dramaforge plan myshow -e 1          # 每鏡秒數與 Flow 額度估算
python -m dramaforge board myshow -e 1         # 分鏡審核頁 out/ep01_board.html
python -m dramaforge gen myshow -e 1           # 產生鏡頭工作卡 → flow → 下載 → ingest → 再 gen 收件與自動審片
python -m dramaforge flow myshow upscale -e 1  # 選定的鏡頭免費升級 1080p（10 秒內 0 點）
python -m dramaforge build myshow -e 1         # 配音、字幕、混音、輸出 out/ep01_final.mp4
python -m dramaforge archive myshow            # 過程檔 zip
```

### Flow 額度（Google AI Pro）

Pro 每月 1,000 點，另有每天 50 點，都不能累積到下個月（Google Flow 說明頁，2026-12 讀取）。
Omni Flash 1.2：360p 每秒 1 點、720p 每秒 3 點，超過 10 秒的部分加倍；10 秒內的片段升級到 1080p 不扣點。

| 做法 | 每集（24 鏡、每鏡平均生成 2 次） | 三集 |
|---|---|---|
| 360p 生成 + 免費升級 1080p（預設） | 約 186 點 | 約 560 點 |
| 直接 720p 生成 | 約 560 點 | 約 1,680 點（超過 Pro 每月額度） |

`plan` 會照你的分鏡算出實際點數；在 `project.json` 填 `flow_credits_available`，它會告訴你夠不夠。
定裝圖用 Flow 生圖，官方說明頁沒列點數，用之前在 Flow 設定裡看。

離線試跑（不花額度）：把 `project.json` 的 `video_providers`／`image_providers` 改成 `["mock"]`。

## 示範專案

`examples/demo` 是第 1 集〈第一條〉24 鏡、88.5 秒的分鏡（取自參賽計畫裡的方向 A，只是範例，故事還沒定）。改成 mock 跑完約 40 秒，輸出通過規格檢查。

## 改用付費 API（選用）

1. `cp .env.example .env`，填你要用的金鑰，`set -a; . ./.env; set +a`。
2. `pip install google-genai`（用 Gemini 才需要）。
3. 改 `project.json`：

```jsonc
"video_providers": ["gemini-omni", "flow"],  // 第一個是使用中的流程，其餘備用；用 `workflow` 指令切換，不會自動換
"image_providers": ["gemini-image"],
"tts_providers": ["gemini-tts"],
"route_strategy": "order",          // "cheapest" = 每鏡從清單裡挑估價最低的
"draft_resolution": "360p", "final_resolution": "720p",
"prices": {"gemini-omni:360p": 0.05}  // 沒有內建單價的服務，自己填每秒美元（數字只是示範）；設了 budget_usd 就一定要有單價
```

4. `bible.json` 每個角色填 `voice`，例如 `{"provider": "gemini-tts", "voice": "Kore"}`。
5. `python -m dramaforge providers myshow` 確認顯示 `ready`，先用 `gen --shots S01` 試一鏡。

Gemini 與 fal 的 adapter 依官方文件寫成，**還沒用真金鑰驗證**，第一次用請先試單鏡。

## 文件

- [docs/01-platform-survey.md](docs/01-platform-survey.md)：Flova 運作方式、各家影片／圖片／配音服務比較與選擇
- [docs/02-architecture.md](docs/02-architecture.md)：架構、分鏡 schema、和 Flova 的對應、預算估算
- [docs/03-google-flow-agent.md](docs/03-google-flow-agent.md)：Google Flow 沒有 API 時，agent 怎麼接
- [docs/04-poc.md](docs/04-poc.md)：技術 PoC，6 鏡試拍逐項量測能不能做到 Flova 這類平台的水準
- [docs/05-development.md](docs/05-development.md)：repo 現況、本機環境準備、接下來的開發順序
- [docs/06-contest-rules.md](docs/06-contest-rules.md)：金魚AI短劇大獎賽官網規則整理
- [docs/07-seedance.md](docs/07-seedance.md)：Seedance 流程：和 Flow 交替、版本與價格
- [docs/08-contest-strategy.md](docs/08-contest-strategy.md)：依評分標準的製作策略、中文字處理、可借用的開源專案
- [AGENTS.md](AGENTS.md)：給 Claude Code、Antigravity 等 agent 的工作守則與開發說明
- [skills/](skills/)、[.claude/skills/](.claude/skills/)：見上面的「Skill」
- [templates/](templates/)：編劇範本、分鏡範本與填好的範例

## 專案資料夾

```
myshow/
  project.json  bible.json
  episodes/ep01.shots.json
  refs/                 定裝圖、場景圖、首影格
  takes/ep01/S03/       t01.mp4 + t01.json（每一版都留）
  audio/ep01/           TTS
  build/ep01/           正規化片段、subs.ass/srt、vo.wav（可匯入剪映精修）
  handoff/              Google Flow 工作卡、inbox/
  out/                  ep01_final.mp4、過程檔 zip
  log/ledger.jsonl  log/prompt_log.csv
```

## 測試

```bash
python -m unittest discover -s tests -v
```
