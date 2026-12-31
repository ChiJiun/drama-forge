---
name: short-drama-edit
description: 短劇剪輯、字幕、混音、成片檢查與比賽交件準備。使用者說「剪成一集」「字幕有錯」「節奏太慢」「成片檢查」「準備交件」時使用。
license: MIT
---

# 剪輯與交件

`run` 會自動串接、裁成 1080×1920、24 fps、混音、燒字幕並檢查規格，輸出 `out/epNN_final.mp4`。這份寫的是機器不會判斷的部分。

## 剪之前

- 每一鏡都要有選好而且看過的版本。
- 片段開頭有呆站，用 `select 專案 -e N S03 t01 --trim 0.5` 從 0.5 秒開始用。片段要比鏡頭長才裁得了；已經升級過的會自動用 1080p 那一份。不夠長時，`select` 和 `build` 會提醒鏡尾有幾秒是定格。
- 太長就先縮沒有新資訊的鏡頭，不要縮重話之後的反應。
- 改秒數就改分鏡檔的 `duration`，整集仍要在 81–99 秒。

## 聲音

- **先跑自動 QA 再人工聽審**：`python -m dramaforge qa 專案 -e N --backend heuristic --video-defects` 會自動抓出無聲原生對白（`< -50 dB`）、尾音疑似切字（最後 0.15 秒 `> -24 dB`）、**黑幀閃屏（`>= 0.2s`）與畫面定格（`>= 1.0s`）**；加上 `--asr` 可比對中文字幕準確率，`--apply` 會自動把未過關版本取消選用。
- **雙軌音訊原則**：
  - **螢幕內開口對白（`native`）**：優先保留影片模型原生口型與環境音，字幕自動顯示 `text`。遇多音字或數字念歪，在分鏡填 `"spoken_text"` 改用單一讀音的同音錯別字（如「重抽」→「蟲抽」、「還沒」→「孩沒」、數字寫中文、長句加逗號氣口）後重抽該鏡，**不改原始字幕 `text`**；不要硬拿 TTS 蓋過正在張嘴的近景畫面，容易對不上嘴型且產生死寂感。
  - **畫外音／系統廣播／旁白（`vo`）**：由 TTS 合成並混音，確保全集音色 100% 一致。支援免費台灣國語 `edge-tts`（`zh-TW-HsiaoChenNeural`／`zh-TW-HsiaoYuNeural`；注意微軟伺服器偶發單一聲線斷線，切換其他聲線即可）、免費本機音色克隆（中文實測優先看 `IndexTTS2` 或 `Fish Audio S2 Pro` zero-shot；`f5-tts` 中文長文錯誤率偏高且驚嘆號易飄聲，建議只用於短句）、或付費 `elevenlabs`。同樣支援 `spoken_text` 校正發音而不改字幕。
- **逐鏡音效（`sfx_cues`）、分場環境底噪（`Location.ambience`）與多段配樂（`bgm_segments`）**：
  - 每集**務必配置合法 BGM 或場景底噪（`Location.ambience`）**，避免切進字卡或台詞間隙時出現死寂斷裂（`build`／`check` 現會自動執行 `check_final_audio` 偵測 `>= 1.0s` 靜音斷層或全片死寂率 `> 15%`）。
  - 可在 `bible.json` 每個場景設定 `"ambience": "room:indoor|office|wind|hum|city"`（5 種免費離線程序化環境底噪，預設 `-28 dB`）或自備環境音檔，`assemble.py` 會依場景自動連續拼接並淡入淡出，徹底消滅數位死寂。
  - 可在各鏡頭填 `sfx_cues` 套用 8 種內建免費程序化音效（`preset:ding`、`chime`、`buzz`、`whoosh`、`impact`、`glitch`、`heartbeat`、`click`）或自備音效檔；**切到單人／空景鏡頭時務必清掉上一鏡殘留的腳步或雜音**，避免誤導觀眾。
  - 可在分鏡檔填 `bgm` 或多段 `bgm_segments`（依起訖鏡頭切換曲目與音量，並在反轉／吐槽字卡前填 `"file": "silence"` 製造 0.5–1 秒抽空留白；關鍵微弱人聲或氣聲處將 BGM 壓低 `-12` 至 `-18 dB`）；有台詞時預設會自動側鏈壓低音量。
- **內建電影級終剪（J-Cut／L-Cut、統一調色／LUT 與 35mm 底片顆粒）**：
  - **J-Cut / L-Cut 聲音交疊**：可在分鏡鏡頭填 `"j_cut": 0.3`（讓下一鏡 VO 提早 0.3 秒在畫面切過去前發聲）或 `"l_cut": 0.5`（讓本鏡原生環境音／台詞尾音延續 0.5 秒到下一鏡反應鏡頭），消除生硬硬切感。
  - **頭尾猶豫裁切**：AI 影片常在第 0–0.4 秒呆站或尾段加速，組片前可用 `--trim 0.3`～`0.5` 裁掉起手停頓。
  - **統一電影調色與底片顆粒**：可在 `project.json` 的 `spec` 設定 `"color_grade": "film_neutral|cinema_warm|cinema_cool|noir_teal"`（或 `"lut_file": "luts/film.cube"`）搭配 `"film_grain": 3`～`5`（在燒字幕前統一套用），把不同批次生成的 AI 鏡頭拉成同一顆鏡頭的質感，同時維持字幕銳利。
  - **色彩空間鎖定**：`assemble.py` 匯出最終 MP4 時已自動標記 `bt709`（`colorspace`/`primaries`/`trc`），防止 QuickTime、Safari 與 YouTube 播放時偏暖發白。
- **音樂版權紅線**：嚴禁直接從紅果短劇、抖音、商用影視平台或未授權網站擷取 BGM。所有配樂必須為合法可商用／免版稅來源（CC0、Pixabay Music、YouTube Audio Library、或付費期間正式下載之 Suno／商用 AI 配樂——注意 Suno 2026/09 新規下免費試用下載與 Remix 無商用權，且台灣智財局認定純 AI 曲無著作權，須保留提示詞與訂閱收據作存證），放進專案後務必記下授權來源與網址以供比賽申報。

## 終剪潤飾（選配）

`dramaforge build` 已內建粗剪、字幕、響度標準化、統一調色／顆粒、分場底噪、J/L-Cut 與 1080×1920 24fps 規格檢查；若還需要複雜動態字卡動畫或進階多軌微調，可把 `build/epNN/` 與 `out/epNN_final.mp4` 匯入 **剪映／CapCut 或 DaVinci Resolve** 微調後，再跑 `python -m dramaforge check 影片 專案` 確認符合比賽規格與無死寂空拍。

## 看成片

先自己抽影格看，再請使用者從頭看完並聽完：

1. 前 3 秒看得懂有事發生；結尾停在懸念。
2. 字幕沒有錯字、沒有擋到臉或文字鏡頭，斷行沒有切開詞。
3. 相鄰兩鏡的光線、服裝和站位接得起來。
4. 揭曉和重話之後，反應有留夠。
5. 沒有假字、浮水印、真實品牌、帳號、網址、QR Code。

有問題只修那一鏡：`review 專案 -e N S08 fail --note "原因"`，再 `run`，會重生、重剪。
使用者同意後才跑 `python -m dramaforge approve 專案 -e N --final`。成片之後又重剪，就要再看一次。

## 交件前

規則以 `docs/06-contest-rules.md` 和官網公告為準。

- [ ] 第 1–3 集都完成，`python -m dramaforge check 影片 專案` 顯示 OK
- [ ] 三集連著看，角色外型和聲音一致
- [ ] `python -m dramaforge ledger 專案` 列出的工具，全部寫進作品申報表；程式排版的文字鏡頭和字型也要寫
- [ ] 音樂、字型的授權來源記好了
- [ ] `python -m dramaforge archive 專案` 打包過程檔

註冊、上傳作品和勾同意條款由使用者本人做。
