# Skill：電影級鏡頭 Prompt（咒語）寫作指南

`dramaforge/prompts.py` 會自動把景別、運鏡、場景／角色錨點、動作、對白口型指引、自然物理與光影、風格與禁止事項組裝成高訊號 prompt。
你在分鏡檔裡要精雕的是 `action`、`camera`、`sfx`、台詞 `style` 與 `spoken_text`（以及 Keyframe-First 2K 首影格咒語）。

## 1. 動作鏡頭五要素（`action`，英文為主效果最穩）

每一鏡控制在 1–2 句精準視覺描述，只寫**鏡頭拍得到的物理動作**，不寫抽象心理：

1. **起始姿態 → 單一清楚動作 → 停點**：3–4 秒只做一個動作；多動作就拆鏡。
2. **微表演（Micro-acting）**：用眼神、呼吸、手部小動作取代「呆站唸詞」。
3. **視線與螢幕方向鎖定**：寫清楚看左／看右／看鏡頭／低頭看手，跨鏡蒙太奇要鎖定運動向量（例如 `moves from bottom-left to top-right`）。
4. **物理細節與重量感**：布料晃動、紙張抖動、喉結滾動、肩線下沉，畫面立刻有真人感。
5. **13+ 安全表達**：張力靠光影反差、景深與距離感，不靠血腥。

### 好壞對照（改寫範本）

| 平庸寫法（AI 容易呆站或臉僵） | 電影感寫法（微表演＋視線＋物理動作） |
|---|---|
| `Azhe is shocked and asks a question.` | `Azhe freezes mid-step, eyebrows shooting up as his fingers tighten around the slip; he glances down, then snaps his eyes back up, exhaling sharply as he speaks.` |
| `Akai laughs proudly.` | `Akai leans back slightly with a half-smirk, chin tilting up, eyes crinkling as he taps the golden ticket once with his thumb.` |
| `They talk in the hallway.` | `Over Azhe's shoulder, Akai shifts his weight forward, lowering his voice while glancing toward the closed door.` |

## 2. Keyframe-First 2K 首影格咒語（Nano Banana 3）

做 2K 劇照首影格（`refs/frames/epNN_SXX.png`）時，一張圖就決定整鏡的電影感，咒語照這個結構寫：

- **構圖與直式安全區**：`Vertical 9:16 cinematic film still, rule-of-thirds framing, subject positioned in upper two-thirds with clean headroom, lower third uncluttered for subtitles.`
- **焦段與景深**：特寫／近景用 `85mm f/1.8 shallow depth of field, creamy background bokeh`；雙人中景／環境用 `35mm anamorphic lens, natural depth`。
- **電影打光（不要平光）**：明確寫主光方向與色溫對比，例如 `warm tungsten key light from camera-left sculpting the cheekbone, cool teal ambient fill in the background, subtle rim light separating hair and shoulders`。
- **真實質感**：`natural skin texture with subtle pores, authentic fabric wrinkles, fine 35mm film grain, candid movie frame`。
- **明確排除**：`no text, no subtitles, no watermark, no logos, no extra bystanders`。

切到 `kind: "i2v"` 後，`prompts.py` 會自動省略冗長的場景與服裝重述，讓影片模型專注把這張 2K 劇照演活、不閃爍變形；因此 `i2v` 鏡頭的 `action` 只要寫「怎麼動、看哪裡、怎麼講話」即可。

## 3. 運鏡（`camera`）

- 用單一明確的片場用語，**不要在一鏡裡塞兩個互斥運鏡**（例如不要同時寫 `whip pan` 又寫 `slow push-in`）：
  - 情緒壓迫：`slow push-in, 85mm shallow DOF`
  - 日常寫實：`subtle handheld breathing, 35mm lens`
  - 對手戲張力：`over-the-shoulder static, gentle rack focus to speaker`
  - 反轉揭示：`locked-off medium shot, slight tilt up`
  - 物件特寫：`macro insert, shallow DOF, subtle drift`

## 4. 聲音與台詞（`sfx`、`style`、`spoken_text`）

- **`sfx`（去物件化守則）**：只寫純聲學描述（如 `fluorescent hum, distant Taipei scooter traffic, crisp paper rustle, soft metallic chime, shimmer`），**絕不寫不在畫面裡的實體名詞**（如 `bell`、`clock`、`alarm`、`dog`、`phone`、`gun`），否則 2V 模型會在畫面上憑空變出銅鈴、時鐘或動物。
- **手機／道具去品牌化守則**：凡是 `action` 提到手機、螢幕、筆電或招牌，一律明確加上 `unbranded matte black, blank dark screen, no logo, no UI, no readable text`，防止模型自動腦補 Apple Logo 或假來電綠紅按鈕。
- **台詞 `style`（語氣不要留空）**：給具體聲線與節奏提示，例如 `low, tense, slightly breathless` 或 `dry sarcasm, calm pace`，原生對白（`native`）的表演張力會明顯提升。
- **發音防呆（`spoken_text`）**：遇到多音字（如「重抽」→ `"spoken_text": "從抽"`）、數字（「98」→「九十八」）或長句斷氣，改寫在 `spoken_text` 並用逗號標氣口；**不要改原始 `text`**，字幕仍顯示正確繁體中文。
- **模式分工**：
  - `native`：螢幕內張嘴說話（`prompts.py` 會自動附帶口型同步與鏡尾留白提示）。
  - `vo`：畫外音／系統廣播／旁白（畫面閉嘴，交由 TTS 合成）。
  - `caption`：純畫面文字或訊息提示。

## 5. 活背景與環境耦合咒語（`env_motion`）

`i2v` 首影格若只寫人物動作、不寫背景動態，2V 模型常會把雲海、窗簾或遠景凍成靜態海報。在 `Location.env_motion`（場景預設）或 `Shot.env_motion`（單鏡覆寫）填入以下情境化動態，`prompts.py` 會自動注入 `Background motion` 並為靜態運鏡補上微視差：

| 場景類型 | `env_motion` 參考範本 |
|---|---|
| **奇幻／雲海／水景** | `golden clouds drifting slowly behind the architecture, luminous particles gently rising, subtle shimmering ripples across the mirror water` |
| **白天室內窗景** | `gentle morning breeze softly swaying sheer curtains, fine sunlit dust motes drifting in window beams, distant clouds creeping past the glass` |
| **科技／工廠空間** | `automated overhead pods gliding quietly along distant ceiling tracks, soft status lights pulsing subtly on machines, faint air-vent movement on hair and fabric` |
| **家庭生活／暖燈** | `warm candle flame gently flickering casting soft moving highlights, subtle fan breeze lightly fluttering paper edges on the wall` |
| **台灣雨夜騎樓** | `fine evening rain streaks falling softly through cool streetlight halo, tiny ripples tapping across wet puddles, faint out-of-focus headlights passing` |
