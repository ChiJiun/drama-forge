# 07 Seedance 流程

透過 fal.ai 呼叫 ByteDance Seedance，按量付費，和 Google AI Pro 的 Flow 額度無關。
它和 Flow 是兩套獨立流程，一次用一套，可以隨時交替。
規格與價格讀自 fal 官方頁（2026-12-26），花錢前請再確認一次。

**狀態：請求格式依官方文件寫成，並用假的 HTTP 回應測過；還沒用真金鑰跑過。第一次請只試一鏡。**

## 怎麼換

1. 到 fal.ai 開帳號取得金鑰，設成環境變數（不要寫進任何檔案）：
   - PowerShell：`$env:FAL_KEY = "..."`
   - bash：`export FAL_KEY=...`
2. `python -m dramaforge workflow myshow seedance --budget 10` 切換流程，並設定整部最多花幾美元（也可以填版本名稱，如 `seedance-2.5-fal`）。
   它只改 `project.json` 的 `video_providers` 和 `budget_usd`。`video_providers` 的第一個是使用中的流程，後面是備用。
3. 在 `project.json` 設定解析度和預算：

```jsonc
"draft_resolution": "360p",   // 不用改：會自動往上取該模型有的最低解析度；改成 480p 的話，換回 Flow 會變 720p（三倍點數）
"final_resolution": "720p",
"budget_usd": 10              // 就是 --budget；沒設時 run 會停下來問；已花費加已送出的工作會超過時就停，不會再送出
```

4. `python -m dramaforge plan myshow -e 1` 看估價。
5. `python -m dramaforge gen myshow -e 1 --shots S01` 先試一鏡，滿意再跑整集。

換回 Flow：`python -m dramaforge workflow myshow flow`。已經選好的 take 都會保留；
付過錢還沒收的 Seedance 工作、已下載還沒收的 Flow 影片，不論目前用哪一套都會先收進來，不會重做。
只換某一鏡：在分鏡的那一鏡填 `"provider": "seedance-fal"`。

## 有額度就用，沒有就停

- 有 `FAL_KEY` 且流程是 Seedance 時，`next` 會直接給付費的 `[run] gen`，附上估價與最多會花多少（含自動重試）。
- 沒有金鑰、fal 拒絕金鑰或餘額用完、`budget_usd` 不夠：停下來，不會換到別的模型或別的流程。
- 每鏡最多自動付費「`takes_per_shot` + `auto_retry`」次，都不能用就停在 `[human]`，由使用者決定要不要再付。
- 沒設 `budget_usd` 時，`next`／`run` 會停在 `[human]` 問上限，不會自己開始。直接執行 `gen` 仍然可以，那時上限就是 fal 帳戶餘額。

## 可選版本

| `video_providers` 名稱 | 模型 | 單次長度 | 參考圖 | 480p | 720p | 1080p |
|---|---|---|---|---|---|---|
| `seedance-fast-fal` | Seedance 2.0 Fast | 4–15 秒 | 9 | $0.116* | $0.2419 | — |
| `seedance-fal` | Seedance 2.0 | 4–15 秒 | 9 | $0.145* | $0.3034 | $0.682 |
| `seedance-2.5-fal` | Seedance 2.5 | 4–30 秒 | 30 | $0.2205 | $0.473 | $1.164 |
| `seedance-2.6-fal` | Seedance 2.6 | 4–30 秒 | 30 | — | $0.518* | $1.274* |

單位是每秒美元。`*` 是由官方 token 單價換算的估計值，實際以 fal 帳單為準。

整集估算（`examples/demo`，24 鏡、88.5 秒、每鏡平均生成 2 次，用各模型最低解析度）：
Fast 約 $23、2.0 約 $28、2.5 約 $43、2.6 約 $102（2.6 沒有 480p）。

## 和 Flow 不一樣的地方

- **最短 4 秒**：3 秒的鏡頭會生成並計費 4 秒，剪接時只用前面的部分。
- **首影格和參考圖不能同時用**：有首影格（含 `continue_from`）時走 image-to-video，只送首影格；
  臉的一致性靠那一格。新角色在這一鏡才進場時，不要用 `continue_from`。
- **參考圖會標名字**：prompt 後面自動加 `@Image1 is 阿哲; ...`。
- **沒有免費升級 1080p**：`build` 會用 ffmpeg 放大到 1080×1920。
- **付費工作不會重複買**：送出前就會寫 `takes/.../.tNN.fal-job`，審片、記帳、選片都存好才刪；沒有 ffmpeg（無法審片）就不會送出。檔案還在時，那一鏡的 `gen` 只收件、不送新工作。
  中途改了 prompt、解析度等設定，舊工作的影片會留檔但不選用，再跑一次 `gen` 才用新設定重新計費。
- **要人工處理的情況**：送出時斷線或 fal 回 5xx（不確定 fal 有沒有收），或 fal 已經找不到工作。`gen` 會印出檔案位置；
  送出結果不明時，整批在那一鏡就停下，不會再送後面的鏡頭；
  先到 fal 後台的請求紀錄確認有沒有扣款，再刪掉那個檔重生。agent 不要自己刪。
  若那筆其實有扣款，刪掉後程式就不再計入，請把 `budget_usd` 調低同樣金額。
- **首影格要是 9:16**：2.5／2.6 有首影格時，輸出比例跟著首影格走。

## 比賽注意

申報表要列出實際用到的工具與模型。`log/prompt_log.csv` 每一列都有工具和模型名稱，換模型後照它填。

## 來源

- [Seedance 2.0](https://fal.ai/models/bytedance/seedance-2.0/reference-to-video/llms.txt) ·
  [2.0 Fast](https://fal.ai/models/bytedance/seedance-2.0/fast/reference-to-video/llms.txt) ·
  [2.5](https://fal.ai/models/bytedance/seedance-2.5/reference-to-video/llms.txt) ·
  [2.6](https://fal.ai/models/bytedance/seedance-2.6/reference-to-video/llms.txt)
- [fal queue API](https://fal.ai/docs/documentation/model-apis/inference/queue.md)
