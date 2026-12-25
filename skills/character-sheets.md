# Skill：定裝圖與角色描述段

1. 每個角色寫一段固定描述（英文）：年齡、性別、臉型或髮型、眼鏡等配件、服裝顏色與材質、一個辨識特徵。
   例：`21-year-old Taiwanese man, short black hair, black thick-rimmed glasses, dark green store vest over a grey hoodie, red string bracelet on left wrist`
2. `dramaforge refs PROJECT` 產生正面、側面、全身三張；挑滿意的放進 `bible.json` 的 `ref_images`。
3. 前三集不換裝。換裝 = 新角色描述段 + 新定裝圖。
4. 不露臉的角色（如紅衣女客）設 `show_face: false`，描述裡寫清楚「臉永遠看不到」。
5. Omni Flash 1.2 每次最多帶 6 張參考圖（每角色 3 張、最多 2 個角色）；三人同框的鏡頭拆成兩人鏡或過肩鏡。
