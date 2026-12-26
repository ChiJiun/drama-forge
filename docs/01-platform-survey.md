# 01 平台調查：Flova 怎麼做、各家生成服務能不能接

調查日期 2026-12-25。價格與規格會變，正式花錢前請再到官方頁確認。

## Flova 的工作方式（我們要模仿的部分）

Flova 是「agent 主導」的影片工作區，官方文件描述的流程是：

1. **輸入**：用聊天描述，或上傳劇本、圖片、影片、音訊當參考。
2. **規劃**：複雜任務先寫劇本與分鏡，等使用者確認再動手；簡單任務直接做。
3. **分鏡審核**：可以在聊天裡改，也可以自己改分鏡。
4. **逐鏡頭生成**：每個鏡頭生成素材，所有版本都留在專案裡可比較。
5. **鏡頭層級指定**：用 @ 或資源選擇器指定某個素材，只改某一鏡、其他不動。
6. **組裝與剪輯**：agent 把素材組成影片，使用者可在清單、畫布、剪輯檢視微調。
7. **Skills**：常用流程、prompt、參考素材可以存成 Skill 重複使用。
8. **匯出**：輸出成片，或匯入剪映（CapCut）再剪。
9. **持久化**：劇本、參考、結果、決定都存在專案裡，不必重講背景。

對應到 drama-forge：`episodes/*.shots.json` 是分鏡、`bible.json` 是角色與場景參考庫、
`takes/` 保留每一版、`select` 指令是「只換某一鏡」、`.claude/skills/` 是可重用的做法與 prompt 寫法、
`log/` 是持久化與過程檔。見 [02-architecture.md](02-architecture.md)。

## 影片生成服務比較（直式短劇角度）

| 服務 | 怎麼接 | 單次長度 | 9:16 | 角色一致性 | 原生音訊 | 大約價格 |
|---|---|---|---|---|---|---|
| **Google Flow**（Omni Flash 1.2） | **沒有官方 API**，只有網頁；用訂閱額度 | 3–15 秒，可延伸 | 有 | 參考圖、首尾影格 | 有（英文調校最好） | 含在 Google AI 訂閱額度 |
| **Gemini Omni Flash 1.2**（Gemini API） | 官方 API（Interactions API），按秒計費 | 3–15 秒（首尾影格模式 3–10 秒），延伸到 30 秒 | 有 | 最多 6 張參考圖（每角色 3 張、2 個角色）、參考影片每段 3 秒 | 有；只有英文經過評估 | 720p 約 US$0.07/秒 |
| Veo 3.1（Gemini API 預覽版） | 已於 2026-10-22 停用，Google 建議改用 Omni Flash | — | — | — | — | — |
| **Seedance 2.0**（fal.ai） | REST queue API | 4–15 秒 | 有 | 最多 9 張參考圖 + 3 段參考影片 + 3 段參考音訊 | 有，含對嘴 | 按 video token：480p–1080p 每千 token US$0.014 |
| Kling 3.0 / O3 | 官方或第三方 API | 3–15 秒 | 有 | 參考圖 | 3.0/O3 有 | 720p 約 US$0.075/秒（無聲）到 US$0.15/秒（1080p 有聲） |
| Runway API | 官方 API，一個金鑰可呼叫自家 Gen-4.5 及 Veo、Kling、Seedance、Omni Flash 等 | 依模型 | 依模型 | 依模型 | 依模型 | 1 credit = US$0.01；Gen-4.5 12 credits/秒、Omni Flash 1.2 7 credits/秒 |

### 結論

- **主力畫面：Omni Flash 1.2。** 和比賽計畫的 Flow 主線同一個模型家族，所以「Flow 網頁」與
  「Gemini API」兩條路產出的畫面風格一致，可以混用。
- **補難鏡頭：Seedance 2.0。** 參考素材上限最寬（9 張圖），大動作和複雜運鏡比較穩。
- **不建議**再加第三家影片模型：工具越多，角色越容易跑掉，申報表也越長。
- **Runway API** 是「一把金鑰打多家」的備案，適合想比較模型但不想開很多帳號時用。

## 圖片（定裝圖、首影格）

Gemini 的 Nano Banana 系列（Gemini API `generate_content`，可指定 9:16、可帶參考圖）。
第三方整理的 2026-10 價格：2.5 Flash Image 每張約 US$0.039，Nano Banana 2.1 1K 每張約 US$0.034。
Flow 網頁內也能生圖，用訂閱額度。

## 配音（TTS）

| 服務 | 中文 | 一致性 | 大約價格 |
|---|---|---|---|
| Gemini TTS | 支援繁體／簡體中文腳本；30 個預設聲線 + 延伸聲線庫；單次最多 2 位說話者 | 固定預設聲線名稱即可 | 按輸入 token 與輸出音訊 token 計費 |
| ElevenLabs | 多語模型支援中文 | 固定 voice_id | v3 約每百萬字 US$100（訂閱折算） |
| MiniMax speech-2.8 | 中文為主力語言之一 | 固定聲線 | 每百萬字 US$60–100 |

**台灣口音沒有任何一家公開評測**，一定要用自己的台詞試聽。
影片模型的原生對白目前只有英文經過評估，所以中文台詞建議走「TTS 配音 + 少對嘴鏡頭」。

## 來源

- [Flova：How Flova Works](https://flova.ai/docs/en/How_Flova_Works)
- [Gemini API：Veo 3.1（含預覽版停用公告）](https://ai.google.dev/gemini-api/docs/veo)
- [Gemini API：Omni Flash 生成與編輯影片](https://aistudio.google.com/docs/omni)
- [Grainzilla：Gemini Omni 1.2 Flash in the Gemini API（2026-11-06）](https://grainzilla.com/how-to-use-gemini-omni-1-2-flash-in-the-gemini-api-references-conversational-edits-and-extensions-for-your-edit/)
- [eesel：Gemini Omni 1.1 Flash pricing](https://www.eesel.ai/blog/gemini-omni-1-1-flash-pricing)
- [Wireflow：Google Flow API（說明 Flow 沒有官方 API）](https://www.wireflow.ai/blog/google-flow-api)
- [fal.ai：Seedance 2.0 reference-to-video](https://fal.ai/models/bytedance/seedance-2.0/reference-to-video/llms.txt)
- [Runway API pricing](https://docs.dev.runwayml.com/guides/pricing/)
- [DEV：Kling API pricing 2026](https://dev.to/evan-dong/kling-ai-video-generation-pricing-complete-cost-breakdown-for-developers-2026-3fnp)
- [Gemini API：Speech generation](https://ai.google.dev/gemini-api/docs/speech-generation)
- [invideo：TTS pricing compared（2026-08）](https://invideo.io/blog/ai-voice-model-pricing/)
- [activepieces：Nano Banana API pricing](https://www.activepieces.com/blog/nano-banana-api-pricing-cost-per-image-in-2026.md)
