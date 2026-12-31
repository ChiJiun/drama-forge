# drama-forge

> **只負責寫劇本？** 只要讀下面的「[編劇看這裡](#編劇看這裡)」，其他都可以跳過。

模仿 [Flova](https://flova.ai/docs/en/How_Flova_Works) 的 agent 式 AI 短劇製作流程，
專為「金魚 AI 短劇大獎賽」的直式短劇（9:16、1080×1920、24 fps、H.264 `bt709`、燒錄繁中字幕、每集 81–99 秒）設計。

**劇本 → 分鏡 JSON → 角色／多角度場景參考庫 → 逐鏡生成（Flow 平行排隊／API）→ 自動審片與 QA → 台灣配音／底噪／音效／J·L-Cut 混音與字幕 → 電影調色組片 → 規格檢查 → 過程檔封存**

## 核心特色

- **零外部套件依賴**：純 Python 3.10+ 標準函式庫 + `ffmpeg`（含 `libass`、`libx264` 與中文字型），無金鑰也能用 `mock` 離線跑完整集。
- **可替換供應商（零預算到付費皆可）**：
  - **影片**：Google Flow（工作卡交接給瀏覽器 agent，支援 **2–4 張安全平行排隊**加速）、Gemini App、Gemini Omni Flash 1.2、Seedance 2.0／Fast／2.5／2.6（fal.ai）、Open Higgsfield API（Happy Wan／Seedance 2.5／2.0／Kling 4.0／MAGI-2）、內建真字型 `textcard`、`mock`。
  - **圖片**：Google Flow（Nano Banana）、Gemini App、Gemini Image、`mock`。
  - **配音**：免費台灣國語 `edge-tts`（`zh-TW-*`）、免費本機聲紋克隆 `f5-tts`、Gemini TTS、ElevenLabs、`mock`。
- **連戲、活背景與 0 點數預演**：
  - 支援 **Keyframe-first `i2v`**、活背景環境動態（`Location.env_motion` / `Shot.env_motion`＋靜態鏡防凍結微視差）、尾幀接續（`continue_from`）、連戲特徵鎖（`Character.lock_tokens`）、跨造型／跨年齡鎖臉（`Character.base_character`）與外觀／表演分離（`Character.personality`）。
  - 支援 **0 點數有聲動態分鏡預演（`animatic`）** 與視覺化分鏡板（`board`，含白話景別、9:16 構圖草圖與 90 秒節奏條），在花第一點影片額度前先聽先看完整 90 秒節奏。
  - 支援多角度場景空景（`refs --angles side,topdown,low|all`）、逐鏡指定場景板或 AI 無字底圖疊真字（`Shot.location_plate`），以及複雜構圖的 3D 灰模預演選配流程。
- **電影級後製與聲音設計（全離線）**：
  - 全域電影調色預設（`film_neutral`／`cinema_warm`／`cinema_cool`／`noir_teal`）或自訂 `.cube` LUT，搭配微幅 35mm 底片顆粒（`film_grain`）與 `bt709` 色彩空間鎖定；先調色再燒字幕，維持字幕銳利。
  - 5 種免外部素材環境底噪（`Location.ambience`：`room:indoor|office|wind|hum|city`）跨鏡無縫鋪底並於 VO 時側鏈閃避，根除數位死寂。
  - 8 種內建程序化音效（`preset:ding|chime|buzz|whoosh|impact|glitch|heartbeat|click`）、分場 BGM 淡入淡出／戲劇停拍（`Episode.bgm_segments`）、電影級 `j_cut`／`l_cut` 聲音交疊、切鏡 15ms 防爆音淡入淡出與中文智慧標點斷行字幕。
- **自動審片、2V 防雷護欄與合規存證**：
  - `validate` 主動攔截參考圖缺檔與上限、禁用品牌字、靜態鏡未設 `env_motion`、SFX 實體物件外溢、多音字／數字未設 `spoken_text`、手機螢幕缺無標誌約束、4 秒內動作過載、單集場景／造型過載與陌生觀眾字卡姓名斷鏈。
  - `qa` 支援離線偵測黑畫面、定格、原生對白無聲與尾音截斷，並可接本機 Whisper ASR 與 Gemini Vision 自動審片（`--apply` 自動退回重做）；`build`/`check` 同步檢查成片死寂空拍。
  - `project.json` 的 `budget_usd` 會在超支前硬停；每次生成寫入 `log/ledger.jsonl` 與 `log/prompt_log.csv`（含 sha256、估計費用與採用紀錄），比賽要求過程檔時直接 `archive` 打包。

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

會用 Claude Code 的話，也可以下載整個專案，在資料夾裡說「用 `short-drama-write` 幫我寫劇本」。寫出來的格式一樣（內建 0–3 秒開場 Hook 與對白防呆），還能用 `short-drama-review` 先審一次。

## 整體流程與分工

```text
編劇：想法 → 劇本
製作：劇本 →（agent）審稿、拆分鏡、定裝與多角度場景圖 →【你看分鏡】→（agent）生成、QA 審片、調色混音剪輯 →【你看成片】→ 交件
```

你只需要做三件事：**交劇本、看一次分鏡、看一次成片**。用 Google Flow 或 Gemini App 時，還要先在瀏覽器登入。

| 步驟 | 誰做 | Skill | 得到什麼 |
|---|---|---|---|
| 1. 寫劇本 | 編劇 | `short-drama-write` | 符合 0–3 秒黃金鉤子、角色台詞清楚的劇本 |
| 2. 審劇本 | agent | `short-drama-review` | 劇情漏洞、拍不出來的句子、比賽違規檢查 |
| 3. 拆分鏡 | agent | `short-drama-storyboard` | 每鏡秒數、鏡位、動作、`spoken_text` 與 J/L-Cut 規劃 |
| 4. 定裝與場景圖 | agent | `short-drama-art` | 跨造型鎖臉定裝圖、多角度空景與無字底圖／真字字卡 |
| 5. 看分鏡 | **你** | | 一頁看完角色、場景和每一鏡。**同意後才開始生成影片** |
| 6. 生成 | agent | `short-drama-produce` | Flow 平行排隊（2–4 張）或 API 生成、自動監看收件、自動擋黑畫面與跳切 |
| 7. 審片 | agent | `short-drama-review` | 對照圖 + `qa`（黑畫面／定格／無聲／ASR／Vision）檢查，不合格退回重生 |
| 8. 剪輯 | agent | `short-drama-edit` | 1080×1920、24 fps、調色＋顆粒＋底噪／音效／BGM＋燒錄字幕成片與規格檢查 |
| 9. 看成片 | **你** | | 台詞口音、情緒與字幕由人聽過看過才算完成 |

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
- 免費升級 1080p 要回到做那支影片的帳號。可以分次做，下載後程式會看畫面指紋對應，不怕順序不同。
- 用付費工具但沒設 `--budget` 時，`run` 會先停下來問你上限。
- 切換前先用 `run --from` 收完已下載的影片。同一集盡量用同一個工具，臉和色調比較一致。

`--account` 只是好認的名稱，不要填信箱或密碼；登入由你自己做。要同時登入兩個 Google 帳號，可以用兩個 Chrome 個人資料。

## Skill

在這個資料夾開 Claude Code 會自動載入，用講的就會觸發，也可以輸入 `/short-drama`。

| Skill | 對它說 | 效果 |
|---|---|---|
| [short-drama](.claude/skills/short-drama/SKILL.md) | 「這是劇本，幫我做成影片」「下一步是什麼」 | 總控：帶著整個流程走，需要你決定時才停 |
| [short-drama-write](.claude/skills/short-drama-write/SKILL.md) | 「把想法寫成劇本」「改對白」 | 問答成稿，內建 0–3 秒開場 Hook、情緒節奏與短劇對白防呆 |
| [short-drama-storyboard](.claude/skills/short-drama-storyboard/SKILL.md) | 「拆分鏡」「這集太長」 | 拆成符合比賽秒數的分鏡表，處理 Match-Cut 軸線、去塑膠演技、3D 灰模預演與字卡配額 |
| [short-drama-art](.claude/skills/short-drama-art/SKILL.md) | 「做定裝圖」「背景的字是亂碼」 | 跨造型鎖臉、`lock_tokens`、多角度場景空景與 AI 無字底圖疊真字規範 |
| [short-drama-produce](.claude/skills/short-drama-produce/SKILL.md) | 「開始生成」「換帳號」「這鏡重做」 | Flow 2–4 張安全平行排隊、自動監看收件、關鍵英雄鏡 720p 與重做管理 |
| [short-drama-review](.claude/skills/short-drama-review/SKILL.md) | 「審劇本」「這一鏡可不可以用」 | 三環檢查（劇本／鏡頭／成片）搭配 `qa` 自動偵測，只列問題與退回步驟 |
| [short-drama-edit](.claude/skills/short-drama-edit/SKILL.md) | 「剪成一集」「準備交件」 | 調色、底片顆粒、底噪／SFX／BGM、J/L-Cut、繁中字幕、規格檢查與交件清單 |

Antigravity 等其他 agent 不會自動載入，[AGENTS.md](AGENTS.md) 會指引它們去讀同一份檔案。

改編自 [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)（MIT，授權聲明在各 skill 的 `LICENSE`），改成台灣繁體用語、對應本專案的格式與比賽規則，並整合 2026 Q4 實戰最佳實務。

## 目前做得到與做不到的

- **做得到**：劇本匯入、分鏡審核頁、真字型／AI 無字底圖字卡、工作卡與素材搬移、Flow 平行排隊與 `flow watch` 自動監看入庫、離線黑畫面／定格／無聲／尾音截斷／成片死寂偵測、審片對照圖、Whisper ASR 與 Gemini Vision QA、免費台灣國語 `edge-tts` 與 `f5-tts`、底噪／SFX／BGM／J·L-Cut 混音、電影調色與底片顆粒、規格檢查、過程檔封存。核心管線皆有離線單元測試。
- **還沒用真的服務試過**：Gemini App 的工作卡、Seedance 和 Gemini 的付費 API。
- **一定要人做**：登入 Google、同意分鏡、聽成片的口音與情緒、上傳參賽。
- **中文字**：影片模型常把中文寫錯，所以要讀懂的字由 `textcard` 用真字型排成獨立鏡頭（可搭配 AI 無字底圖 `location_plate`），背景則留白。做法見 [short-drama-art](.claude/skills/short-drama-art/SKILL.md)。

## 完整指令（預設：Google Flow 網頁 + Google AI Pro 額度）

```bash
# 需求：Python 3.10+、ffmpeg（含 libass、libx264）、中文字型（建議 Noto Sans TC）
cp -r examples/demo myshow                              # 用示範專案試；自己的劇本改用上面的 import
python -m dramaforge validate myshow                    # 結構與品質護欄檢查
python -m dramaforge refs myshow --angles all           # 產生定裝圖與多角度場景工作卡
python -m dramaforge flow myshow                        # 寫出 handoff/BATCH.md 與 handoff/AGENT_PROMPT.md
#   → 你或瀏覽器 agent 照 BATCH.md 在 Flow 生成（可 2–4 張安全平行排隊）、直接下載
python -m dramaforge flow myshow watch --from ~/Downloads   # 自動監看下載資料夾並跳過暫存檔入庫（或用 ingest 單次收件）
python -m dramaforge refs myshow                        # 收進定裝圖與場景圖
python -m dramaforge fit myshow -e 1 --apply            # 依配音長度調整鏡頭秒數
python -m dramaforge plan myshow -e 1                   # 每鏡秒數與 Flow 額度估算
python -m dramaforge animatic myshow -e 1               # 0 點數有聲 90 秒動態分鏡預演 out/ep01_animatic.mp4
python -m dramaforge board myshow -e 1                  # 視覺分鏡審核頁 out/ep01_board.html
python -m dramaforge gen myshow -e 1                    # 產生鏡頭工作卡 → flow → 下載 → watch/ingest → 再 gen 收件與初審
python -m dramaforge qa myshow -e 1 --asr --video-defects --apply  # 自動偵測無聲、尾音截斷、黑畫面與定格，退回不合格鏡頭
python -m dramaforge flow myshow upscale -e 1           # 選定的鏡頭免費升級 1080p（10 秒內 0 點）
python -m dramaforge build myshow -e 1                  # 配音、底噪、SFX、BGM、J/L-Cut、調色、字幕、輸出 out/ep01_final.mp4
python -m dramaforge check myshow/out/ep01_final.mp4 myshow        # 獨立執行規格與死寂空拍檢查
python -m dramaforge archive myshow                     # 過程檔 zip
```

### Flow 額度（Google AI Pro）

Pro 每月 1,000 點，另有每天 50 點，都不能累積到下個月（Google Flow 說明頁，2026-12 讀取）。
Omni Flash 1.2：360p 每秒 1 點、720p 每秒 3 點，超過 10 秒的部分加倍；10 秒內的片段升級到 1080p 不扣點。

| 做法 | 每集（24 鏡、每鏡平均生成 2 次） | 三集 |
|---|---|---|
| 360p 生成 + 免費升級 1080p（預設） | 約 186 點 | 約 560 點 |
| 僅關鍵英雄鏡頭（2–3 鏡）用 720p，其餘 360p + 升級 | 約 210–230 點 | 約 650 點 |
| 全部直接 720p 生成 | 約 560 點 | 約 1,680 點（超過 Pro 每月額度） |

`plan` 會照你的分鏡算出實際點數；在 `project.json` 填 `flow_credits_available`，它會告訴你夠不夠。
離線試跑（不花額度）：把 `project.json` 的 `video_providers`／`image_providers` 改成 `["mock"]`。

## 示範專案

`examples/demo` 是第 1 集〈第一條〉24 鏡、88.5 秒的分鏡範例。改成 `mock` 跑完約 40 秒，輸出可直接通過規格檢查。

## 配音與付費 API 設定（選用）

### 免費台灣國語配音（零 API 費用）

- **`edge-tts`**（推薦）：安裝 `pip install edge-tts`，在 `project.json` 設 `"tts_providers": ["edge-tts"]`，角色 `voice` 填台灣語音（例如 `zh-TW-HsiaoChenNeural`、`zh-TW-YunJheNeural`、`zh-TW-HsiaoYuNeural`）。
- **`f5-tts`**（本機聲紋克隆）：需本機安裝 F5-TTS 與參考音檔；注意台詞避免濫用驚嘆號（`validate` 會自動提醒）。

### 改用付費 API（Gemini / Seedance / ElevenLabs）

1. `cp .env.example .env`，填你要用的金鑰，`set -a; . ./.env; set +a`。
2. `pip install "google-genai==2.31.*"`（用 Gemini 才需要）。
3. 改 `project.json`：

```jsonc
"video_providers": ["gemini-omni", "flow"],  // 第一個是使用中的流程，其餘備用；用 `workflow` 指令切換，不會自動換
"image_providers": ["gemini-image"],
"tts_providers": ["gemini-tts"],
"route_strategy": "order",                   // "cheapest" = 每鏡從清單裡挑估價最低的
"draft_resolution": "360p", "final_resolution": "720p",
"prices": {"gemini-omni:360p": 0.05}         // 沒有內建單價的服務，自己填每秒美元（示範數字）；設了 budget_usd 就一定要有單價
```

4. `bible.json` 每個角色填 `voice`，例如 `{"provider": "gemini-tts", "voice": "Kore"}`。
5. `python -m dramaforge providers myshow` 確認顯示 `ready`，先用 `gen --shots S01` 試一鏡。

Gemini 與 fal 的 adapter 依官方文件寫成，**還沒用真金鑰驗證**，第一次用請先試單鏡。

## 文件

- [docs/01-platform-survey.md](docs/01-platform-survey.md)：Flova 運作方式、各家影片／圖片／配音服務比較與選擇
- [docs/02-architecture.md](docs/02-architecture.md)：架構、分鏡 schema、和 Flova 的對應、預算估算
- [docs/03-google-flow-agent.md](docs/03-google-flow-agent.md)：Google Flow 沒有 API 時，agent 怎麼接
- [docs/04-poc.md](docs/04-poc.md)：技術 PoC，6 鏡試拍逐項量測能不能做到 Flova 這類平台的水準
- [docs/05-development.md](docs/05-development.md)：repo 現況、本機環境準備、版本升級紀錄與開發順序
- [docs/06-contest-rules.md](docs/06-contest-rules.md)：金魚 AI 短劇大獎賽官網規則整理
- [docs/07-seedance.md](docs/07-seedance.md)：Seedance 流程：和 Flow 交替、版本與價格
- [docs/08-contest-strategy.md](docs/08-contest-strategy.md)：依評分標準的製作策略、中文字處理、可借用的開源專案
- [docs/09-community-best-practices.md](docs/09-community-best-practices.md)：2026 Q4 台灣與技術社群實戰整理（去塑膠演技、草稿升級鐵律、三環檢查與版權存證）
- [AGENTS.md](AGENTS.md)：給 Claude Code、Antigravity 等 agent 的工作守則與開發說明
- [.claude/skills/](.claude/skills/)：7 個短劇製作 Skill（見上面的「[Skill](#skill)」）
- [templates/](templates/)：編劇範本、分鏡範本與填好的範例

## 專案資料夾

```text
myshow/
  project.json  bible.json
  episodes/ep01.shots.json
  refs/                 定裝圖、多角度場景圖、無字底圖、首影格
  takes/ep01/S03/       t01.mp4 + t01.json（每一版都留）
  audio/ep01/           TTS 配音、環境底噪、音效、BGM
  build/ep01/           正規化片段、調色 LUT、subs.ass/srt、vo.wav（可匯入剪映精修）
  handoff/              工作卡（BATCH.md / AGENT_PROMPT.md）、inbox/、pack/（給新帳號的素材包）
  out/                  ep01_final.mp4、ep01_board.html、過程檔 zip
  log/ledger.jsonl  log/prompt_log.csv  log/reviews/（審片對照圖與 QA 結果）
```

## 測試

```bash
python -m unittest discover -s tests -v
```
