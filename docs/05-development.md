# drama-forge 開發說明與接下來的路線

更新：2026-12-26（台灣時間）。Repo：`ChiJiun/drama-forge`（private，main）。
這份是給你本人和電腦上的 agent（Claude Code、Antigravity 等）接手用的；agent 的規則在 [AGENTS.md](../AGENTS.md)。比賽規則另見 [06-contest-rules.md](06-contest-rules.md)。

## 1. 這個 repo 是什麼

模仿 Flova 的 agent 式 AI 短劇製作流程，目標是「金魚AI短劇大獎賽」：
直式 9:16、1080×1920、24 fps、H.264 MP4、繁中字幕燒進畫面、每集 81–99 秒。

流程：**劇本 → 分鏡 JSON → 角色／場景參考庫 → 逐鏡生成 → 自動審片選版 → 配音與字幕 → ffmpeg 組片 → 規格檢查 → 過程檔封存**

- 純 Python 標準函式庫 + ffmpeg（需 libass、libx264、中文字型如 Noto Sans TC）。
- 沒有金鑰也能用 `mock` 供應商離線跑完整集。
- 預設畫面來源：Google Flow 網頁（用 Google AI Pro 附贈額度），以「工作卡交接」方式讓瀏覽器 agent 或你操作。

## 2. 目錄與模組

```
dramaforge/
  cli.py          所有指令入口（python -m dramaforge <cmd>）
  schema.py       project / bible / episode / shot 的資料結構與驗證
  script_import.py 填好的劇本範本 → project / bible / 分鏡（import 指令）
  project.py      專案資料夾讀寫
  prompts.py      從 bible + 分鏡組出每鏡 prompt
  router.py       檢查目前流程能不能做這一鏡、估價；不自動換供應商
  providers/      mock | gemini（Omni Flash / 圖片 / TTS）| fal_seedance（2.0／Fast／2.5／2.6）| elevenlabs | flow_handoff（Flow 與 Gemini App 工作卡）| textcard（畫面文字）
  generate.py     逐鏡生成、收件、自動審片、自動重生、continue_from 抽首影格
  flow_batch.py   Flow 工作卡（handoff/BATCH.md、AGENT_PROMPT.md）、ingest、upscale 卡、點數估算
  next_step.py    判斷專案目前卡在哪一步，自動決定下一步（next／run 指令）
  review.py       審片對照圖、逐鏡 pass／fail、使用者同意分鏡與成片的紀錄
  media.py        ffprobe 摘要、黑畫面／跳切／定格／黑邊偵測
  audio.py        TTS、字幕 .ass/.srt、依配音長度拉長鏡頭（fit）
  assemble.py     正規化（裁 9:16、24fps、黑邊用模糊背景補滿）→ 串接 → 混音 → 燒字幕 → check
  board.py        分鏡審核 HTML（縮圖、秒數、台詞）
  lint.py         validate 的提醒（缺參考圖、每角色超過 3 張參考圖、台詞比鏡頭長、特寫用配音）；禁用品牌字由 schema.py 檢查
  ledger.py       log/ledger.jsonl、prompt_log.csv（比賽可能要求的過程檔）
  poc.py          PoC 報告：角色對照表、鏡頭接續 SSIM、對白音量、節奏、速度與點數、規格
docs/  01 平台調查 · 02 架構 · 03 Flow 怎麼用 agent 接 · 04 PoC · 05 開發說明（本檔）· 06 比賽規則 · 07 換成 Seedance · 08 依評分標準的製作策略
examples/  demo（24 鏡 88.5 秒範例）· poc（6 鏡 21.5 秒）
.claude/skills/ 短劇技能包：short-drama（總控）、-write、-storyboard、-art、-produce、-review、-edit（改編自 drama-skills，MIT）
templates/ 劇本範本 script-template.md、填好的範例 script-example.md、給編劇的 script-writer.md 與 writer-claude-prompt.md
tests/     python -m unittest discover -s tests -v（Windows 11 + ffmpeg 9.1 全過）
AGENTS.md  給 agent 的工作守則
```

## 3. 常用指令

```bash
python -m dramaforge import myshow 劇本.md       # 用填好的劇本範本建立新專案
python -m dramaforge validate myshow
python -m dramaforge next myshow                # 自動判斷下一步
python -m dramaforge workflow myshow seedance   # 切換影片流程（flow／seedance）
python -m dramaforge refs myshow                # 定裝圖工作卡 / 收件
python -m dramaforge flow myshow                # 寫出 Flow 工作卡
python -m dramaforge flow myshow ingest --from ~/Downloads
python -m dramaforge plan myshow -e 1           # 秒數與 Flow 點數估算
python -m dramaforge board myshow -e 1          # 分鏡審核頁
python -m dramaforge gen myshow -e 1            # 生成 / 收件 / 自動審片
python -m dramaforge flow myshow upscale -e 1   # 10 秒內片段免費升 1080p
python -m dramaforge build myshow -e 1          # 配音、字幕、混音、成片
python -m dramaforge poc myshow -e 1            # PoC 報告
python -m dramaforge archive myshow             # 過程檔 zip
```

## 4. 目前狀態（實測過的）

- Flow 實測：2 個角色（Flow 內建角色功能，可綁聲音）、5 支 PoC 鏡頭 31 點；〈跟昨天一樣〉3 鏡 15 點，和估算一致。
- 成片：`跟昨天一樣_15s_1080x1920.mp4`、`大夜班試拍_PoC_21.5s_1080x1920.mp4`，規格檢查通過。
- 角色一致：阿哲、月嬸跨鏡都是同一人；延伸鏡接續相似度 0.78（及格 0.6）。
- 已知問題：
  - 延伸（extend）出來的鏡頭有上下黑邊 → 已自動偵測並用模糊背景補滿。
  - 畫面上的文字（守則紙）是亂碼 → 文字一律靠後製字幕或 insert 鏡頭疊字。
  - 原生國語對白與口型沒驗證，需人耳確認；R01 台詞可能在第 5 秒被切。
- Flow 額度：360p 每秒 1 點、720p 每秒 3 點、超過 10 秒加倍；10 秒內升 1080p 免費。Pro 每月 1,000 點 + 每天 50 點。

- Windows 11：全套測試通過；含空白與中文的路徑下，`demo` 用 mock 從 refs 跑到 archive 正常。
- Seedance：獨立流程，用 `workflow` 指令和 Flow 交替；有額度就用、沒有就停。用假的 HTTP 回應測過，**還沒用真的 FAL_KEY 驗證**。
  `gen` 執行中改了 `project.json`（切流程、調預算）或 `bible.json`，做完手上這一鏡就整個停下，不帶 `-e` 時也不會再做下一集；
  自動重試途中使用者已手動選片，就不再付費重試；送出結果不明時，第一次就停下整批。
- 劇本匯入：`import` 會檢查欄位、台詞長度與秒數，第 1–5 節的每一行都要有去處（欄位、表格或範本自己的說明），有問題就列出來、不寫檔。範本的說明文字改了，`script_import.py` 的 `PROSE` 也要跟著改。有畫面文字的鏡頭標成 `still`，由 `textcard` 用真字型排版，不送影片模型，不花錢。
- 一路執行：`run` 會連續執行 `next` 的指令，停在瀏覽器、審片、使用者同意三種關卡。範例劇本用 mock 從 `import` 跑到規格合格的成片。
- 升級 1080p 的下載用畫面指紋對應（`media.fingerprint`，每秒 2 格的縮圖）；門檻在 `flow_batch._Originals`，還沒用真的 Flow 升級檔校準。
- 已知限制：自己做的文字圖改了內容要換檔名，程式只比路徑；同意分鏡後再改分鏡，不會要求重新同意（改到的鏡頭會要求重看）；沒做的舊影片卡會讓之後每批都要用卡片名稱命名。
- 搬移：`workflow` 可換工具、帳號名稱和花費上限，未完成的卡會跟著改，素材整理到 `handoff/pack/`。**Gemini App 的卡沒有在真的網頁上做過**；官方說明沒寫有沒有可見浮水印，第一支要先檢查。
- Gemini Omni：請求欄位已照官方文件與 google-genai 2.31.0 的型別修正，用假的 client 測過，**還沒用真金鑰驗證**。它不像 Seedance 有 `.fal-job` 可以重新收件：送出前先留下 `.tNN.sent`，記帳後才刪；沒拿到影片（斷線、逾時、下載失敗）時，會把估計費用計入預算並停下整批，再由人到 Google 後台確認。`gen` 等待時被中斷，下一次 `next` 會先補記這筆費用，不會直接再買。
- 影片檔不在 git 裡，換機器時要把專案的 `takes/` 一起複製過去才能 `build`。
- 2026-12-30 品質升級（依 EP01 實測回推）：
  - `schema.py` / `prompts.py`：`Shot` 新增 `location_plate`（可設 `"none"` 省略正面空景或指定多角度場景圖），並在俯拍／過肩／側拍／特寫自動補上 3D 透視切換指令，解除單張正面背景貼圖感。
  - `schema.py` / `cli.py`：`Character` 新增 `base_character`，跨造型／跨年齡定裝圖自動帶入基礎角色定裝圖鎖臉；`refs` 新增 `--angles side,topdown,low|all` 產生多角度場景空景工作卡。
  - `schema.py` / `script_import.py` / `prompts.py`：`Character` 新增 `personality` 欄位，將外觀描述與「個性與說話方式」分離，僅在有對白鏡頭輸出 `Performance (...)` 表演指令，避免非對白與定裝圖被個性描述污染。
  - `providers/textcard.py`：新增 `系統/結算/HUD`、`識別/科技/名牌`（含加高識別頭與置中排版）樣式，並升級 `手機/通知` 為暗色鎖屏通知卡（含 `＋`/`－` 金額語意著色）。
  - `lint.py`：`validate` 新增品質護欄（字卡數量 `> 3` 或佔比 `> 12%` 警示、同場景連 4 鏡共用預設正面空景警示、含靜音字卡卻未設 BGM 警示、同後綴角色未綁 `base_character` 警示、自訂 `location_plate` 缺檔警示）。
  - `audio.py`：重寫 `wrap_cjk` 中文智慧斷行，依標點分句並平衡行寬，避免切詞與 1–2 字孤行。
  - `assemble.py`：每個片段頭尾補 15ms 音訊淡入淡出消除切鏡爆音；修正純原生對白（無 VO 軌）被誤降 `-6dB` 且 BGM 無法對原生對白側鏈閃避的問題，並補齊 `aformat=channel_layouts=stereo` 相容 ffmpeg 5.1+；整合逐鏡 SFX 音效層（不隨對白壓低）與多段分場 BGM 切換。
  - `sfx.py`：新增免外部素材的 8 種內建程序化音效（`preset:ding|chime|buzz|whoosh|impact|glitch|heartbeat|click`）與自訂音檔疊加（`Shot.sfx_cues`），以及分場 BGM 淡入淡出切換與戲劇停拍靜音（`Episode.bgm_segments`）。
  - `flow_batch.py` / `cli.py`：新增 `dramaforge flow <proj> watch` 自動監看下載資料夾並跳過 `.crdownload`/寫入中暫存檔自動入庫；`--shots`、`--angles`、`--only` 同步支援 PowerShell 免引號陣列輸入。
  - `qa.py` / `cli.py`：新增 `dramaforge qa <proj> -e 1 [--asr] [--vision] [--backend auto|heuristic|whisper|gemini] [--apply]`，離線即可用 ffmpeg 偵測原生對白無聲與尾音截斷，並可接本機 Whisper ASR 與 Gemini Vision 自動審片，搭配 `--apply` 自動退回不合格鏡頭。
  - `.claude/skills/`：同步更新 `short-drama-art`、`short-drama-storyboard`、`short-drama-review`，納入多角度場景、跨造型鎖臉、字卡配額、Match-Cut 軸線鎖定與原生對白聽審門檻。
- 2026-12-31 業內實戰與 EP01 深度檢討升級（對標紅果／Flova 成片質感）：
  - `schema.py` / `assemble.py`：`OutputSpec` 新增全域電影調色預設（`color_grade`: `film_neutral`/`cinema_warm`/`cinema_cool`/`noir_teal`）、自訂 `.cube` LUT（`lut_file`）與微幅 35mm 底片顆粒（`film_grain`），於燒錄字幕前統一套用，消除 AI 片段接縫感並保持字幕銳利。
  - `schema.py` / `sfx.py` / `assemble.py`：`Location` 新增 `ambience`（5 種免外部素材離線程序化環境底噪 `room:indoor|office|wind|hum|city` 或自訂音檔）與 `ambience_gain_db`，依場景自動跨鏡無縫鋪底並於 VO 時側鏈閃避，根除數位死寂。
  - `schema.py` / `audio.py` / `assemble.py`：`Shot` 新增 `j_cut`（VO 提早進聲）與 `l_cut`（原生音軌延續至下一鏡反應畫面），內建電影級聲音交疊剪輯。
  - `lint.py` / `qa.py` / `cli.py`：`lint_episode` 新增 4 項防雷檢查（繁中專案誤用 `zh-CN-*` 語音、`f5-tts` 驚嘆號飄聲風險、無 BGM＋無底噪死寂風險、混用未升 1080p 片段）；`qa.py` 新增離線 `check_final_audio()` 並在 `build`/`check` 自動提示死寂空拍。
  - `tests/test_pro_features.py`：新增 `test_cinema_polish_grade_ambience_jlcut_and_guardrails` 與 `test_review_fixes_jcut_trailing_silence_rms_and_lint`（10 項測試全過），驗證調色、顆粒、環境底噪 RMS 一致性、J/L-Cut 邊界、片尾靜音偵測與防雷護欄。
  - `.claude/skills/`：全套 7 個技能（含補齊 `short-drama-write` 紅果 0–3 秒 Hook 與對白防呆，及 `short-drama-art`/`storyboard` 的 AI 無字底圖疊真字、Blender／3D 灰模預演選配流程）全數更新到位；`short-drama-produce` 與 `flow_batch.py`（`AGENT_PROMPT.md`）同步支援 Google Flow 安全平行排隊（2–4 張卡）加速與防錯配規則。
  - `providers/higgsfield.py` / `providers/__init__.py` / `tests/test_higgsfield.py`：新增 Open Higgsfield API 影片供應商（純 stdlib，支援 `higgsfield-happy-wan`、`higgsfield-seedance-2.5`、`higgsfield-seedance-2.0`、`higgsfield-kling-4.0`、`higgsfield-magi-2`，並支援 `workflow <proj> higgsfield --budget <usd>` 與 `HF_KEY`/`HF_CREDENTIALS`）；依官方文件撰寫並完成離線單元測試，首次實戰請先用 `--shots S01` 試單鏡。
  - **零點數前製視覺化 × 動態活背景升級**（`schema.py` / `prompts.py` / `script_import.py` / `lint.py` / `board.py` / `animatic.py` / `cli.py` / `next_step.py` / `.claude/skills/` / `templates/`）：
    - `Location.env_motion`、`Shot.env_motion` 與 `prompts.py` 活背景注入＋`static`/`locked` 運鏡自動補微視差（解除 `i2v` 背景貼圖凍結感）。
    - `lint.py` 新增 5 項 0 點數 2V 防雷檢查（靜態背景風險、SFX 實體物件外溢如 `bell`、中文多音字／阿拉伯數字發音、手機／螢幕未加去品牌約束、4 秒內動作過載與高風險 2V 詞彙）。
    - 新增 `dramaforge animatic PROJECT -e N [--hd] [--no-audio]`：0 點數產出 9:16 有聲動態分鏡片（無圖自動繪製構圖安全區草圖、有首影格自動 `zoompan` 模擬運鏡、隔離快取試唸全部 `native`＋`vo` 台詞並混入底噪／SFX／BGM 與字幕）。
    - 升級 `board.py`：白話中文景別字典、無圖內嵌 9:16 SVG 構圖線稿與字幕安全區、頂部 90 秒節奏條＋BGM 段落條、`env_motion` 與 `spoken_text` 狀態顯示。
    - 新增 `.claude/skills/short-drama-storyboard/references/visual-recipes.md`（12 套新手白話鏡頭配方），並同步更新 6 個 `short-drama-*` skill 與劇本範本；新增 `tests/test_previs_and_living_bg.py` 覆蓋驗證。
    - **模組六：劇本連貫性與 90 秒結構約束**：`short-drama-write` 加入 90 秒空間／跳時硬預算、3 集初審改編指引與陌生觀眾「盲看五問」；`short-drama-review` 將未點名資訊斷鏈、單集過載碎剪與跨集脫節列為必修／重要門檻；`templates/script-writer.md` 新增「承接上場／推往下場」欄；`lint.py` 新增單集 `> 4` 場景、`> 3` 同角色造型變體與字卡人名未鋪墊預警。

## 5. 最大的痛點：檔案搬運

Flow 沒有 API，也沒有「存到雲端硬碟」。雲端瀏覽器下載的檔案進不了雲端工作區，Flow 最近也擋下雲端瀏覽器。
**在你電腦上跑 Claude Code 是最直接的解法**：Claude Code 用 Claude in Chrome 操作 Flow，
下載進 `~/Downloads` 後直接 `flow ingest --from ~/Downloads`，不用再上傳。

### 本機環境準備（Windows）

1. 安裝 Python 3.10+、Git、ffmpeg（`winget install Gyan.FFmpeg`），確認 `ffmpeg -filters` 有 `ass`。
2. 安裝 Noto Sans TC 字型。
3. `git clone https://github.com/ChiJiun/drama-forge && cd drama-forge`
4. `python -m unittest discover -s tests -v` 確認全過。
5. Chrome 裝好 Claude in Chrome 擴充並登入；Flow 用你的 Google 帳號。

## 6. 接下來的開發（建議順序）

### P0：讓本機一條龍跑起來（1 天內）
1. 本機用一個短專案從 ingest 跑到 build，確認 Windows 路徑、字型、ffmpeg 都 OK。
2. 寫 `flow watch`：監看下載資料夾，新檔依 Flow 檔名或時間自動對到鏡頭（取代手動 ingest）。
3. 把 Flow 操作寫成固定 skill（放進 `short-drama-produce`）：開專案、用 Flow 代理一次送多鏡、等完成、下載 720p，減少分頁卡住。

### P1：聲音（初審平台評分看「角色外型與聲音一致性」）
4. 決定對白方式：Flow 原生國語 vs TTS 配音。用同一句台詞各做一版比較口音、口型。
5. 若用 TTS：每角色固定聲線（Flow 角色綁聲、Gemini TTS 或 ElevenLabs），`fit` 自動拉長鏡頭。
6. 加 ASR 檢查（例如 Whisper 本機跑）：自動比對生成的對白和劇本，抓錯字、被切掉的尾音。

### P2：品質自動化
- 影音審片（台詞、口型）目前照 `short-drama-review` 的 `video-review.md` 手動做。
7. vision 審片：`review` 會做好影格和定裝圖的對照圖，由 agent 看圖記 pass／fail，不合格自動重生。還可以做：直接呼叫多模態模型判斷，不經過 agent。
8. 字幕樣式與安全區（避開 App 介面遮擋的上下區域）。
9. 匯出剪映／DaVinci：輸出 FCPXML 或 EDL，方便人工精修。

### P3：正式產製（1/6 17:00 截止）
10. 定故事方向、寫第 1–3 集劇本（每集 81–99 秒，約 24 鏡）。
11. `plan` 確認三集約 560 點（360p + 免費升級），Pro 額度內。
12. 每天的 50 點優先拿來試鏡；1/4 前三集初剪完成，留 2 天修。
13. `archive` 打包過程檔，填作品申報表（工具：Google Flow / Omni Flash 1.2、Nano Banana、TTS 工具）。

### 備案
- Seedance（fal.ai）補對嘴特寫、大動作，或整集替換：2.0 的 720p 每秒 US$0.3034、1080p 每秒 US$0.682（fal 官方頁）。步驟見 [07-seedance.md](07-seedance.md)。
- Gemini API（Omni Flash 1.2，720p 約每秒 US$0.07）可全自動，但要付費、不能用 Pro 額度。

## 7. 給 agent 的規則重點
- 不要在 commit / PR 留 Claude 署名。合併後刪掉不需要的分支與 worktree。
- 付費影片：使用者設了 `FAL_KEY` 並切到 Seedance，就可在 `budget_usd` 內使用，沒設上限時 `run` 先問；其他付費 API（圖片、TTS）先問。Flow 用額度前在報告寫預計點數。
- 每次生成都要進 ledger，比賽可要求 14 天內交 prompt 與中間檔。

## 8. 近期升級里程碑（2026-12）
- 新增 `Character.lock_tokens`（借鏡 `zenstory-ai/drama-skills` 連戲特徵鎖）、`prompts.py` 強制 `NO BGM`／非說話者閉嘴／去塑膠光澤約束、`assemble.py` 輸出鎖定 `bt709` 色彩空間、`qa.py` 新增 `--video-defects`（離線 `blackdetect`＋`freezedetect`）。
- 完整彙整 2026 Q4 台灣與技術社群實戰與開源短劇專案於 [09-community-best-practices.md](09-community-best-practices.md)，並同步寫入 `.claude/skills/`（三招治塑膠演技、靜默鏡拆分、草稿升級鐵律、三環檢查與版權存證規範）。
