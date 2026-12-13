# 網域調查 v2：主動參與討論、促進話題熱度（存檔）

> 子代理網路調查（2026-12-13），公開學術與法規資料整理，非法律意見。
> 設計結論已濃縮進 `analysis-v2.md`；此處保留依據與來源供查證。

## 執行摘要

1. 「討論量/搜尋量與成交量、波動率同步或短暫領先」相對穩固；「討論量可靠預測漲跌方向」不穩固。領先尺度依資料粒度：小時級約 30–60 分鐘、週資料約 1–2 週，週以上方向效果常消失或反轉。
2. 單一普通帳號一則發言對平台級熱度的邊際影響通常不可測量；影響取決於追蹤數、是否首發資訊、平台排序放大、是否提供新資訊。
3. 台灣紅線＝「收受報酬＋對個別證券提供分析/推介」兩要件。不收錢不賣課大幅降低投顧執照風險，但不豁免：散布不實、意圖影響價格、未揭露利益、協調性誤導。
4. 證據不支持「跟著熱度發言就能引導熱度/價格」。早期參與易成資訊來源節點，晚期是回聲；重複發文邊際遞減且可能被視為洗版。
5. 只有本機事件資料時，誠實可做的是描述性統計：發言後窗口計數 vs 同時段基線 vs **安慰劑時點**，附樣本數與「未建立因果」標籤。

## 一、實證（研究 → 發現 → 領先關係）

- Da/Engelberg/Gao (2011, JF)：Google SVI +1SD → 次週異常報酬 +18.7bps、第二週 +14.9bps、5–52 週 -28.9bps（反轉）；集中小型股；VAR 中領先成交量約 1 週。
- Barber/Odean (2008)：散戶在注意力事件後淨買入（行為機制）。
- Antweiler/Frank (2004)：留言板量預測**次日成交量/波動**；對報酬方向效果小；反向因果亦存在。
- Baker/Wurgler (2006/2007)：情緒指數為月–年尺度逆勢指標（不同尺度，不矛盾）。
- Cookson/Niessner (2020, JF)：StockTwits 144 萬則；分歧半數來自資訊集合差異；同群體分歧與量關係更強（2.5–4 倍）；財報期量增 1/3 與分歧相關。
- PLOS ONE (2012)：搜尋量領先成交量高峰約 1 天以上。
- GameStop（Springer 2022；Nature HSSC 2025）：貼文量領先交易指標 30–60 分鐘**僅在「行動期」成立**；主流擴散後領先消失——移植台股外部效度有限。
- Eliner/Kobilov; Warkulat (2024)：異常討論量預測散戶量與訂單不平衡；高熱度當日追進者 80–140 日後績效落後。
- SEC IAC (2024)：finfluencer 揭露建議（監理觀察）。

穩固：量與成交量/波動正相關（多國多時期多平台）；效果集中小型散戶股；追高熱度者長期偏弱。
脆弱：因果識別（新聞/財報/價格同時驅動三者）；方向預測；計數無法分辨資訊/情緒/反諷/廣告。
→ wind 的計數與 SVI/留言量同族：只支持「熱度變化」描述，不支持方向或因果語言。

## 二、台灣規範紅線（非法律意見）

- 投信投顧法 §4/§6/§107：投顧業務＝報酬（含間接：聯盟佣金、引流付費社群）＋個別證券分析/推介（含合理價位、買賣時機）。FinTechSpace FAQ：一般統計/理論/公開資訊整理≠建議；個股「合理價位」＝建議。
- 釋字第 634 號：「僅提供一般性投資資訊、非以個別推介為目的」的分享受言論自由。較安全：方法講解、公開資訊附來源日期、個人持倉紀錄（無報酬、個人觀點）、討論不確定性。風險：點名個股給時點/目標價/停損、清單式附行動指示、收費喊單、保證獲利/暗示內線。
- 證交法 §155（§171：3–10 年＋千萬級罰金）：**第 6 款「意圖影響價格而散布流言或不實資料」是发言核心**；誠實意見+資訊為真不該當；意圖由客觀事證推論（发言與自身交易配合、未揭露持倉、多帳號重複、收受利益）。
- 投信投顧公會問答集明覆蓋 YouTube/FB/IG/Line；2023 金管會+NCC/警政署/GM 社群金融廣告治理會議。媒體/自媒體非安全港。
- 中國大陸（風險類型學）：「立帖為證」誤導資訊案沒收+罰款；無證收費薦股非法經營罪判 2 年 4 月。執法三軸：收費、資訊真偽、異常反應。
- 國際：US §17(b) 受報酬促銷必揭露（Kardashian/Pierce；2022 八名 influencer 隱瞞賣出計畫獲利 $100M 案）；FCA FG24/1（不以付費/粉絲數為要件）；IOSCO 2024；FINRA 抽查約 70% 不合規。
- 措辭原則（與事實相符，非法律保證）：揭露持有與無報酬；只用可查證來源附日期；描述方法不指示行動；明示「個人觀察、非投資建議、不保證報酬、價格可能下跌」；避開目標價/時點/確定性斷言。

## 三、參與策略

- 熱度高峰內容多為情緒與重申，新增資訊比例下降；wind 升溫的誠實用途是決定「是否去讀原文」。
- 資訊價值的時間結構：早期首發可查證資訊→引用節點（錯誤成本高）；中期借受眾但必須帶增量；晚期邊際價值最低。
- 平台機制：FB 社團 po文＝新節點進排序池、回覆＝拉回原串借用受眾；PTT po文＝列表位置、推文不移動位置但計數公開；Threads po文進推薦池（冷啟動低、壽命短）。
- 頻率：Hawkes 分支比 <1 自然衰減；重複內容不抬分支比反被降權。**頻率不是策略變數，增量資訊才是**；避免自動重複發文，發言頻率列為自我監控。

## 四、自我影響可測量性

- 微觀：事件序列/Hawkes 自激過程（分支比）、配對串、事件研究+安慰劑時點；宏觀：VAR/Granger/IRF/轉移熵（Granger 領先≠介入效果）。
- 三級誠實分級：①確定性描述（窗口計數 vs 28 日同時段中位數、n、百分位）②關聯推論（桶數≥100 才呈落後相關，附反向檢定）③不該提供（「帶動 X% 上漲」、單串外推、只挑上升樣本）。
- 偏誤清單：自我選擇（起漲才發言）、共同衝擊、反向因果、季節性、平台排序介入。
- 設計守則：不自動發文、不排程重複、不提供最佳發文時機；每個數字可追溯到 event id。

## 五、來源

1. Da/Engelberg/Gao 2011 — https://onlinelibrary.wiley.com/doi/full/10.1111/j.1540-6261.2011.01679.x
2. Barber/Odean 2008 — https://academic.oup.com/rfs/article-abstract/21/2/785/1607197
3. Antweiler/Frank 2004 — https://onlinelibrary.wiley.com/doi/abs/10.1111/j.1540-6261.2004.00662.x
4. Baker/Wurgler 2006 — https://pages.stern.nyu.edu/~jwurgler/papers/wurgler_baker_cross_section.pdf
5. Cookson/Niessner 2020 — https://onlinelibrary.wiley.com/doi/10.1111/jofi.12852
6. PLOS ONE 2012 — https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0040014
7. GameStop 2022 — https://link.springer.com/article/10.1007/s11408-022-00407-w
8. GameStop 2025 — https://www.nature.com/articles/s44260-025-00029-z
9. Warkulat 2024 — https://www.sciencedirect.com/science/article/pii/S1057521924006537
10. Eliner/Kobilov — https://afajof.org/management/viewp.php?n=64120
11. Hawkes 教程 — https://arxiv.org/html/1708.06401v2
12. FinTechSpace FAQ — https://www.fintechspace.com.tw/zh-hant/regulatoryclinicfaq_cat/
13. 投信投顧公會問答集 — https://www.sitca.org.tw/ROC/Legal/
14. 釋字 634 — https://cons.judicial.gov.tw/docdata.aspx?fid=100&id=310815
15. 證交法 155 — https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=G0400001&flno=155
16. 證交法 171 — https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=G0400001&flno=171
17. 金管會 2023 — https://www.fsc.gov.tw/ch/home.jsp?id=96&parentpath=0,2&mcustomize=news_view.jsp&dataserno=202303090008&dtable=News
18. SEC 2022-221 — https://www.sec.gov/newsroom/press-releases/2022-221
19. SEC IAC 2024 — https://www.sec.gov/files/sec-iac-finfluencer-recommendation-11222024.pdf
20. FCA FG24/1 — https://www.fca.org.uk/publication/finalised-guidance/fg24-1.pdf
21. IOSCO 2024 — https://www.iosco.org/library/pubdocs/pdf/IOSCOPD795.pdf
22. 四川證監局 — https://www.csrc.gov.cn/sichuan/c106369/c7561736/content.shtml
23. 中公教育案 — https://finance.ifeng.com/c/8yPPeDCNzf6
24. Meta Threads 排序 — https://transparency.meta.com/features/explaining-ranking/ig-threads-feed/
25. Meta FB feed 排序 — https://transparency.meta.com/features/explaining-ranking/fb-feed/

## 六、設計啟示（全文見 analysis-v2 決定表）

核心只計數／判斷歸外層／輸出措辭黑名單（漲跌承諾、保證、目標價、確定性副詞）／自我影響只做描述級＋安慰劑／不代發不排程不重複／可稽核優先於好看。
