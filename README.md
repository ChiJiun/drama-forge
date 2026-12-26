# drama-forge

> **只負責寫劇本？** 只要讀下面的「[編劇看這裡](#編劇看這裡)」，其他都可以跳過。

模仿 [Flova](https://flova.ai/docs/en/How_Flova_Works) 的 agent 式 AI 短劇製作流程，
為「金魚AI短劇大獎賽」的直式短劇（9:16、1080×1920、24 fps、燒錄繁中字幕、每集 81–99 秒）設計。

**劇本 → 分鏡 JSON → 角色／場景參考庫 → 逐鏡頭生成 → 審片選版 → TTS 配音與字幕 → ffmpeg 組片 → 規格檢查 → 過程檔封存**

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
編劇：想法 → 劇本
製作：劇本 →（agent）審稿、拆分鏡、定裝圖 →【你看分鏡】→（agent）生成、審片、剪輯 →【你看成片】→ 交件
```

你只需要做三件事：**交劇本、看一次分鏡、看一次成片**。用 Flow 或 Gemini App 時，還要先在瀏覽器登入。

| 步驟 | 誰做 | Skill | 得到什麼 |
|---|---|---|---|
| 1. 寫劇本 | 編劇 | `short-drama-write` | 故事、角色、每場要拍到的畫面和台詞 |
| 2. 審劇本 | agent | `short-drama-review` | 劇情漏洞、拍不出來的句子、違規內容 |
| 3. 拆分鏡 | agent | `short-drama-storyboard` | 每鏡秒數、鏡位、動作、台詞；任何格式的劇本都收 |
| 4. 定裝圖、場景圖 | agent | `short-drama-art` | 角色和場景的標準長相，沒有假字 |
| 5. 看分鏡 | **你** | | 一頁看完角色、場景和每一鏡。**同意後才開始生成影片** |
| 6. 生成 | agent | `short-drama-produce` | 每鏡至少一個版本，自動擋掉黑畫面、跳切、太短 |
| 7. 審片 | agent | `short-drama-review` | 影格和定裝圖並排比對，不合格就退回重生 |
| 8. 剪輯 | agent | `short-drama-edit` | 1080×1920、24 fps、燒錄字幕的成片，並檢查規格 |
| 9. 看成片 | **你** | | 台詞、口音和字幕由人聽過看過才算完成 |

## 怎麼開始

**編劇**：見最上面的「[編劇看這裡](#編劇看這裡)」。

**製作**：在這個資料夾開 Claude Code，把劇本貼上或附上，說：

> 這是劇本，幫我做成影片。

`short-drama` 會接手整個流程。背後是同一個指令一直往下跑，也可以自己執行：

```bash
python -m dramaforge import myshow 分鏡.md            # 建立專案；資料夾裡已有專案時不會覆蓋
python -m dramaforge run myshow                       # 自動做到需要人的地方才停，並說明下一步
python -m dramaforge run myshow --from ~/Downloads    # 先收下載好的影片，再往下做
```

想先看成果格式，可以直接匯入範例：`python -m dramaforge import tryit templates/script-example.md`（19 鏡、86 秒）。

## 換帳號、換工具

點數用完或想換工具時，一個指令切換，再 `run` 繼續：

```bash
python -m dramaforge workflow myshow --account 帳號B --credits 1000   # 換另一個 Flow 帳號
python -m dramaforge workflow myshow gemini-app                      # 改用 Gemini App
python -m dramaforge workflow myshow seedance --budget 15            # 改用 Seedance（按秒收費，要 FAL_KEY），整部最多花 15 美元
```

- 做好的影片都在你的電腦，不用搬也不用重做。
- 沒做完的工作卡會自動改成新工具的格式。
- 角色圖、場景圖和固定描述會整理到 `handoff/pack/`，新帳號把這個資料夾上傳就能接著做。
- 每支影片是哪個工具、哪個帳號做的都有紀錄，交過程檔時找得到。
- 免費升級 1080p 要回到做那支影片的帳號。可以分次做，下載後程式會看畫面對應，不怕順序不同。
- 用付費工具但沒設 `--budget` 時，`run` 會先停下來問你上限。
- 切換前先用 `run --from` 收完已下載的影片。同一集盡量用同一個工具，臉和色調比較一致。

`--account` 只是好認的名稱，不要填信箱或密碼；登入由你自己做。要同時登入兩個 Google 帳號，可以用兩個 Chrome 個人資料。

## Skill

在這個資料夾開 Claude Code 會自動載入，用講的就會觸發，也可以輸入 `/short-drama`。

| Skill | 對它說 | 效果 |
|---|---|---|
| [short-drama](.claude/skills/short-drama/SKILL.md) | 「這是劇本，幫我做成影片」「下一步是什麼」 | 總控：帶著整個流程走，需要你決定時才停 |
| [short-drama-write](.claude/skills/short-drama-write/SKILL.md) | 「把想法寫成劇本」「改對白」 | 用問答把模糊的想法變成看得到的畫面 |
| [short-drama-storyboard](.claude/skills/short-drama-storyboard/SKILL.md) | 「拆分鏡」「這集太長」 | 劇本變成分鏡表，台詞不改字，秒數符合比賽 |
| [short-drama-art](.claude/skills/short-drama-art/SKILL.md) | 「做定裝圖」「背景的字是亂碼」 | 角色、場景和畫面文字保持一致 |
| [short-drama-produce](.claude/skills/short-drama-produce/SKILL.md) | 「開始生成」「換帳號」「這鏡重做」 | 生成、收件、重生、搬移素材 |
| [short-drama-review](.claude/skills/short-drama-review/SKILL.md) | 「審劇本」「這一鏡可不可以用」 | 只列問題，並指出該退回哪一步修 |
| [short-drama-edit](.claude/skills/short-drama-edit/SKILL.md) | 「剪成一集」「準備交件」 | 剪輯、字幕、成片檢查和交件清單 |

Antigravity 等其他 agent 不會自動載入，`AGENTS.md` 會指引它們去讀同一份檔案。

改編自 [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)（MIT，授權聲明在各 skill 的 `LICENSE`），改成台灣繁體用語、對應本專案的格式和比賽規則。

## 目前做得到與做不到的

- **做得到**：劇本匯入、分鏡頁、畫面文字排版、工作卡與素材搬移、機器審片、審片對照圖、字幕、剪輯、規格檢查、過程檔。除了 `archive`，其他都有自動測試，測試用的是離線假影片。
- **還沒用真的服務試過**：Gemini App 的工作卡、Seedance 和 Gemini 的 API。
- **一定要人做**：登入 Google、同意分鏡、聽成片的聲音、上傳參賽。
- **聲音不會自動檢查**：台詞和口音要有人聽，或照 [video-review.md](.claude/skills/short-drama-review/references/video-review.md) 送 Gemini 檢查。
- **中文字**：影片模型常把中文寫錯，所以要讀懂的字由程式用真字型排成獨立鏡頭，背景則留白。做法見 [short-drama-art](.claude/skills/short-drama-art/SKILL.md)。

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
2. `pip install "google-genai==2.31.*"`（用 Gemini 才需要）。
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
- [.claude/skills/](.claude/skills/)：見上面的「Skill」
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
  handoff/              工作卡、inbox/、pack/（給新帳號的素材包）
  out/                  ep01_final.mp4、過程檔 zip
  log/ledger.jsonl  log/prompt_log.csv  log/reviews/（審片圖與結果）
```

## 測試

```bash
python -m unittest discover -s tests -v
```
