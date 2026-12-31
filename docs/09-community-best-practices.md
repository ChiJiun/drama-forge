# 2026 Q4 社群實戰與開源短劇工作流精華參考

整理自 2026 年 10–12 月台灣創作者實測、技術論壇（Dcard、V2EX、Reddit、Medium、dev.to）與高星開源短劇 Skill／管線專案，供 `drama-forge` 持續演進與製作團隊查閱。

## 一、已直接整合進 `drama-forge` 的高價值實戰技巧

1. **連戲特徵鎖（`Character.lock_tokens`）**（來源：[zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)）
   - 在 `bible.json` 角色上定義 `lock_tokens`，每顆鏡頭的 prompt 自動原封不動注入關鍵服裝／配件特徵，防止跨鏡漂移。
2. **字幕稿與讀音稿分離（`Line.spoken_text`）**（來源：[V2EX t/1257898](https://jp.v2ex.com/t/1257898)）
   - 燒錄字幕維持正確繁體中文 `text`，影片原生對白與 TTS 改讀 `spoken_text`（同音替換字、中文數字、逗號氣口），徹底避開多音字念歪又不用重抽整鏡。
3. **反塑膠演技與去背景音樂約束（`prompts.py` + `short-drama-storyboard`）**（來源：[hallucination28](https://hallucination28.com/post/ai-actor-subtle-expressions/)、[wilson-men.tw](https://wilson-men.tw/60s-ai-dating-drama/)、[Emily2040/seedance-2.0](https://github.com/Emily2040/seedance-2.0)）
   - 強制加上 `NO BGM`、`non-speaking characters keep mouths closed`、`matte natural skin without plastic sheen`、`grounded contact shadows`。
   - Skill 內建三招治塑膠演技（變臉落差、隱忍克制、眼白與視線偏移）與靜默反應鏡獨立切鏡規則。
4. **色彩空間鎖定 `bt709`（`assemble.py`）**（來源：[dev.to 自動化製片實戰](https://dev.to/killer_scofield_d2f41df11/from-git-repo-to-60-second-product-film-my-automated-video-workflow-with-gpt-63-astra-44oe)）
   - 最終 H.264 輸出明確標記 `-colorspace bt709 -color_primaries bt709 -color_trc bt709`，防止 QuickTime、Safari 與 YouTube 偏暖發白。
5. **黑幀閃屏與定格卡死自動偵測（`qa.py --video-defects`）**（來源：[r/automation](https://www.reddit.com/r/automation/comments/1xdtbob/whats_the_hardest_part_of_automating_your_video/)、[prayer168/multichannel-video-workflow](https://github.com/prayer168/multichannel-video-workflow)）
   - 透過純離線 ffmpeg `blackdetect=d=0.2:pix_th=0.10` 與 `freezedetect=n=0.003:d=1.0`，在拼接前揪出黑幀閃屏與畫面卡死。
6. **草稿定案升級鐵律與三環檢查（`short-drama-review`）**（來源：[Late 2026 AI Video 實測](https://medium.com/the-low-end-disruptor/the-state-of-ai-video-generation-in-late-2026-tools-costs-and-workflows-tested-for-18-faf4578d3432)、[videomaker.cc](https://videomaker.cc/ai-short-drama-character-consistency/)）
   - 360p／480p 草稿定案後絕不用同 prompt 重跑高畫質（重跑相似度僅約 0.59），一律走 Upscale 或 Edit 通道；審片落實臉孔／服裝／空間方向三環檢查。

## 二、值得長期參考與外掛的熱門開源專案（2026 年 12 月）

- **[kajisho5/ffmpeg-skill](https://github.com/kajisho5/ffmpeg-skill)**（19.3k★，MIT）：42 個本地 FFmpeg 剪輯與接觸表驗證工具＋MCP，支援 `--dry-run`、`--plan` 與 EDL／FCPXML／OTIO 匯出，適合作為進階後製外掛。
- **[eternityspring/shuohao-skills](https://github.com/eternityspring/shuohao-skills)**（~8.1k★，Apache-2.0）：零 Token 確定性檢驗腳本＋`staging.json` 俯視走位圖規劃。
- **[zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills)**（~6.3k★，MIT）：12 份短劇 Agent Skill，純文字檔案契約與 `LOCK-*` 連戲鎖定詞。
- **[lixiaoxiao9888-create/manju-laoli-skill](https://github.com/lixiaoxiao9888-create/manju-laoli-skill)**（4.3k★，MIT）：動態單集簡報編譯器、`C1–C41` 機器質檢與 9 條 P0 成本紅線。
- **[HKUDS/ViMax](https://github.com/HKUDS/ViMax)**（~13.8k★，MIT）：依賴順序關鍵幀渲染、平行 2 候選圖＋VLM 裁判挑圖、Code-to-Video 混合路由。
- **[HaD0Yun/CozyClay](https://github.com/HaD0Yun/CozyClay)**（AGPL-3.0）：Three.js 輕量 3D 預演編輯器＋MCP，輸出灰模／深度影片供多角度運鏡對齊。
- **[UnderleveledBuilder/awesome-short-drama-skills](https://github.com/UnderleveledBuilder/awesome-short-drama-skills)**（3.8k★）：收錄 83+ 開源短劇 Skill 與盲測評分的總目錄。
- **中文開源 TTS 橫評參考**：[duevan07/chinese-ai-tts-real-review](https://github.com/duevan07/chinese-ai-tts-real-review)（`IndexTTS2` WER 0.82% 支援中字拼音混寫；`Fish Audio S2 Pro` 盲測表現最佳、建議 zero-shot；`F5-TTS` 中文長文 CER 偏高僅建議短句）。
