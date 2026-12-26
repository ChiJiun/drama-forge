# 02 架構

## 一句話

**劇本 → 分鏡 JSON → 角色與場景參考庫 → 逐鏡頭生成（可換供應商）→ 審片／選 take → 配音與字幕 → ffmpeg 組片 → 規格檢查 → 過程檔封存。**
每一步都是一個指令、讀寫專案資料夾裡的純 JSON 或檔案，所以人和 agent 都能接手任何一步。

```
           ┌────────────┐  agent 寫/改        ┌─────────────┐
  劇本 ───▶│ episodes/  │◀──────────────────▶ │ bible.json  │ 角色描述段、參考圖、聲線
           │ epXX.shots │                     └─────┬───────┘
           └─────┬──────┘                           │
                 │ plan（選供應商、估價）              │
                 ▼                                  ▼
           ┌──────────┐  prompts.py 組 prompt ┌──────────────┐
           │  router  │──────────────────────▶│  providers/  │ mock | gemini-omni | seedance-fal | flow(交接)
           └────┬─────┘  失敗→停下            └──────┬───────┘
                ▼                                     ▼
           takes/epXX/SYY/tNN.mp4 + .json  ──▶  review（自動檢查）──▶ select（人/agent 選版）
                                                                          │
           audio/（TTS）  build/（字幕 .ass/.srt、混音）◀───────────────────┘
                                   ▼
                       out/epXX_final.mp4 ──▶ check（1080×1920／24fps／H.264／81–99 秒）
                                   ▼
                     log/ledger.jsonl + prompt_log.csv ──▶ archive（過程檔 zip）
```

## 和 Flova 的對應

| Flova | drama-forge |
|---|---|
| Agent 先寫劇本與分鏡、等你確認 | agent 寫 `episodes/epXX.shots.json`，`validate` + `plan` 給你看時長與預算，確認後才 `gen` |
| 專案裡的角色／參考素材 | `bible.json`：每個角色一段固定描述（原文貼進每個 prompt）、定裝圖、固定聲線 |
| 每個鏡頭生成、版本都保留 | `takes/epXX/SYY/t01.mp4, t02.mp4…`，旁邊的 `.json` 記錄供應商、完整 request、審片結果 |
| 用 @ 指定素材、只改某一鏡 | `gen --shots S07 --force` 只重生該鏡；`select -e 1 S07 t03 --trim 0.4` 換版 |
| 分鏡檢視 | `board`：一頁 HTML，縮圖、時間碼、景別、動作、台詞、供應商、審片結果，給人確認 |
| 組時間軸 | 分鏡的順序與 `duration` 就是時間軸；`build` 一次輸出 |
| 選不同模型 | `router`：檢查能力（長度、參考圖數、首尾影格、9:16、解析度）並估價；`workflow` 切換 Flow／Seedance，失敗就停下，不自動換 |
| Skills | `.claude/skills/short-drama*`：總控、編劇、分鏡、美術、生成、審查、剪輯，agent 每次照著用 |
| 匯出到剪映 | `build/epXX/` 有每鏡正規化後的片段、`subs.srt`、`vo.wav`，可直接拉進剪映或 DaVinci 精修 |

## 設計決定

1. **純 JSON + 資料夾，不用資料庫。** agent 最擅長讀寫檔案；整個資料夾就是比賽要的過程檔。
2. **供應商是 adapter。** 每家宣告 `Capabilities`（可生成長度、解析度、參考圖上限、支援模式、每秒價格），
   router 只看能力表，不寫死任何一家。新增一家 = 寫一個 class、在 `providers/__init__.py` 註冊。
3. **Google Flow 用「工作卡交接」接。** Flow 沒有 API；`flow` 供應商把每個 take 寫成一張工作卡
   （prompt、設定、要上傳的參考圖），交給瀏覽器 agent 或你本人在 Flow 操作，下載的影片丟進
   `handoff/inbox/`，下一次 `gen` 自動收進來並記錄。全自動則用 `gemini-omni`（同一個模型家族、按秒付費）。
   詳見 [03-google-flow-agent.md](03-google-flow-agent.md)。
4. **畫面與配音分開。** 影片模型的原生對白只有英文經過評估；中文台詞預設 `mode: "vo"`，
   prompt 會要求「沒有人開口」，再用固定聲線的 TTS 配上；要對嘴的少數鏡頭用 `mode: "native"`。
   原生環境音保留，並在人聲出現時自動壓低（sidechain）。
5. **先草稿、後定稿。** `draft_resolution`（預設 360p）用來試鏡頭和節奏，`gen --final` 才用 720p/1080p，
   最後一律 crop/scale 到 1080×1920。
6. **每次生成都記帳。** `ledger.jsonl` 存完整 request、輸出檔 sha256、估計費用；`prompt_log.csv`
   是比賽計畫要的那張表（Excel 可直接開）。`build` 會回填「是否採用」。
7. **離線 mock。** 沒有金鑰也能把整集跑完，檢查時長、字幕位置、混音，再決定要花錢的鏡頭。

## 品質關卡

| 時機 | 指令 | 擋什麼 |
|---|---|---|
| 生成前 | `validate` | 時長不在 81–99 秒、角色／場景 id 打錯、`continue_from` 指向後面的鏡頭、禁用品牌字 |
| 生成前 | `validate` 的提醒 | 參考圖缺檔、超過 Omni／Flow 上限（每角色 3 張、2 個角色）、特寫用配音、台詞講不完 |
| 生成前 | `fit` | 用實際 TTS 長度把講不完的鏡頭拉長（只拉長不縮短） |
| 每個 take | 自動審片 | 太短、不是 9:16、用到的片段裡有黑畫面或跳切 → 不採用並自動重生；畫面定格 → 提醒 |
| 每個 take | 人／vision 模型 | `review` 指令＋`short-drama-review`：臉、手、服裝、辨識特徵、浮水印 |
| 成片 | `build` 內建 `check` | H.264、1080×1920、24 fps、yuv420p、81–99 秒、有音軌 |

## 鏡頭接續

分鏡填 `"continue_from": "S14"`：等 S14 選好版本，自動抽出 S14 剪點那一格存到 `refs/frames/`，
當成 S15 的首影格（並在 prompt 前加「延續首影格的構圖、光線、服裝」）。適合同一個動作跨兩個鏡頭，
例如「轉身」接「走出門」。S14 換版本時會抽新的一格。

## 分鏡 schema（重點欄位）

```jsonc
{
  "id": "S08", "duration": 4.0,            // 在成片裡佔幾秒
  "size": "OTS",                           // ECU CU MCU MS MLS LS ELS OTS POV INSERT
  "location": "store", "characters": ["azhe", "redcoat"],
  "action": "over Azhe's shoulder: the hooded figure leans closer",
  "camera": "static",
  "kind": "ref2v",                         // t2v i2v ref2v frames2v extend
  "first_frame": null, "last_frame": null, // i2v / frames2v 用的靜圖
  "gen_seconds": null,                     // 想多生一點再剪，就填比 duration 大的數
  "lines": [{"speaker": "redcoat", "text": "你……看得到我嗎？", "start": 0.6,
             "mode": "vo", "style": "很輕、沙啞"}],  // vo=TTS 配音 native=模型對白 caption=畫面文字
  "sfx": "dripping water", "keep_native_audio": true,
  "provider": null,                        // 指定某一家；null = 用目前的流程
  "continue_from": null,                   // 填前一鏡 id：用它剪點那一格當首影格
  "selected_take": null, "trim_start": 0.0 // 由 gen/select 填
}
```

## 預算估算（初賽三集）

比賽計畫估 65–75 個成片鏡頭、每鏡約試 3 次、共 200–250 次生成、每次 6–8 秒，約 2,000 秒影片。

- 全部走 Gemini API 的 Omni Flash 1.2、720p：約 **US$140**（每秒 US$0.07）。
- 先用 360p 草稿試構圖、只把選定的鏡頭用 720p 重生，可以再省一截（360p 費率以官方價目為準）。
- 全部走 Flow 網頁：用 Google AI 訂閱的額度，不另外按秒付費，但每一鏡要有人或瀏覽器 agent 操作。
- Seedance 可補少數難鏡頭，也可整集替換；各版本已內建估計單價，實際金額以 fal 帳單為準。
  見 [07-seedance.md](07-seedance.md)。

`plan` 會依目前設定印出每鏡的供應商與估價；`ledger` 印出已花費的估計值。
設了 `budget_usd` 後，`gen` 在「已記錄花費 + 已送出未收回的工作 + 這一次估價」會超過上限時停下，不呼叫供應商。
