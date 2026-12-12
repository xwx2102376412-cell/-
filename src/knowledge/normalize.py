"""Domain TOML loader, Traditional->Simplified Chinese normalizer, and evidence-gated term correction (Tasks C & D).

Invariants:
- Raw ``transcript.json`` in the evidence bundle is opened strictly read-only and verified via
  SHA-256 before and after normalization so original speech evidence is NEVER modified.
- Outputs ``normalized_transcript.json`` and ``correction_log.json``.
- Never silently corrects ambiguous domain terms based on guesswork alone:
  * If a homophone candidate is visually confirmed on an aligned/course slide (``visual_confirmed``)
    OR explicitly supplied as a verified visual/contextual override, it is corrected and logged.
  * If a domain homophone rule requires visual/context corroboration and lacks sufficient support,
    the **original raw text is preserved verbatim** in ``normalized_transcript.json`` and an entry
    with ``applied = False`` and ``confidence_status = "unverified_retained_original"`` is logged
    in ``correction_log.json`` for downstream surfacing in ``09_待验证问题.md``.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..evidence_integrity import compute_sha256
from ..paths import is_reparse_point, validate_single_segment_name
from .evidence import scan_and_sanitize_untrusted_text
from .schema import format_ms_to_hms

# High-coverage deterministic Traditional -> Simplified character table covering Whisper Mandarin drift
_TRAD_TO_SIMP_PAIRS: tuple[tuple[str, str], ...] = (
    ("實", "实"), ("際", "际"), ("操", "操"), ("乾", "干"), ("貨", "货"), ("內", "内"), ("養", "养"),
    ("學", "学"), ("習", "习"), ("聽", "听"), ("後", "后"), ("醫", "医"), ("師", "师"), ("雖", "虽"),
    ("認", "认"), ("為", "为"), ("課", "课"), ("堂", "堂"), ("點", "点"), ("沒", "没"), ("關", "关"),
    ("係", "系"), ("時", "时"), ("間", "间"), ("機", "机"), ("會", "会"), ("繞", "绕"), ("開", "开"),
    ("進", "进"), ("運", "运"), ("營", "营"), ("層", "层"), ("無", "无"), ("謂", "谓"), ("證", "证"),
    ("診", "诊"), ("斷", "断"), ("經", "经"), ("採", "采"), ("購", "购"), ("數", "数"), ("夠", "够"),
    ("對", "对"), ("裡", "里"), ("辦", "办"), ("徹", "彻"), ("準", "准"), ("備", "备"), ("兩", "两"),
    ("個", "个"), ("產", "产"), ("詳", "详"), ("細", "细"), ("標", "标"), ("規", "规"), ("則", "则"),
    ("店", "店"), ("鋪", "铺"), ("怎", "怎"), ("麼", "么"), ("題", "题"), ("優", "优"), ("轉", "转"),
    ("銷", "销"), ("鍵", "键"), ("詞", "词"), ("勳", "勋"), ("誠", "诚"), ("權", "权"), ("瀏", "浏"),
    ("覽", "览"), ("詢", "询"), ("盤", "盘"), ("復", "复"), ("買", "买"), ("賣", "卖"), ("應", "应"),
    ("鏈", "链"), ("價", "价"), ("質", "质"), ("圖", "图"), ("視", "视"), ("頻", "频"), ("連", "连"),
    ("結", "结"), ("統", "统"), ("計", "计"), ("賬", "账"), ("帳", "账"), ("號", "号"), ("選", "选"),
    ("頁", "页"), ("類", "类"), ("別", "别"), ("專", "专"), ("業", "业"), ("門", "门"), ("檻", "槛"),
    ("級", "级"), ("額", "额"), ("單", "单"), ("訂", "订"), ("發", "发"), ("現", "现"), ("場", "场"),
    ("廠", "厂"), ("商", "商"), ("務", "务"), ("戶", "户"), ("客", "客"), ("獲", "获"), ("廣", "广"),
    ("動", "动"), ("態", "态"), ("樣", "样"), ("式", "式"), ("體", "体"), ("驗", "验"), ("評", "评"),
    ("論", "论"), ("價", "价"), ("報", "报"), ("表", "表"), ("格", "格"), ("欄", "栏"), ("項", "项"),
    ("錄", "录"), ("入", "入"), ("處", "处"), ("理", "理"), ("設", "设"), ("置", "置"), ("擊", "击"),
    ("鈕", "钮"), ("搜", "搜"), ("索", "索"), ("薦", "荐"), ("權", "权"), ("重", "重"), ("趨", "趋"),
    ("勢", "势"), ("競", "竞"), ("爭", "争"), ("對", "对"), ("手", "手"), ("優", "优"), ("勢", "势"),
    ("劣", "劣"), ("異", "异"), ("常", "常"), ("錯", "错"), ("誤", "误"), ("檢", "检"), ("查", "查"),
    ("測", "测"), ("試", "试"), ("審", "审"), ("核", "核"), ("過", "过"), ("程", "程"), ("結", "结"),
    ("果", "果"), ("總", "总"), ("結", "结"), ("歸", "归"), ("納", "纳"), ("導", "导"), ("航", "航"),
    ("識", "识"), ("庫", "库"), ("筆", "笔"), ("記", "记"), ("幀", "帧"), ("軸", "轴"), ("齊", "齐"),
    ("語", "语"), ("音", "音"), ("轉", "转"), ("寫", "写"), ("譯", "译"), ("種", "种"), ("條", "条"),
    ("件", "件"), ("萬", "万"), ("億", "亿"), ("塊", "块"), ("錢", "钱"), ("費", "费"), ("資", "资"),
    ("源", "源"), ("訊", "讯"), ("息", "息"), ("網", "网"), ("絡", "络"), ("線", "线"), ("下", "下"),
    ("載", "载"), ("傳", "传"), ("輸", "输"), ("儲", "储"), ("存", "存"), ("檔", "档"), ("案", "案"),
    ("夾", "夹"), ("刪", "删"), ("除", "除"), ("改", "改"), ("變", "变"), ("換", "换"), ("從", "从"),
    ("來", "来"), ("說", "说"), ("話", "话"), ("講", "讲"), ("讀", "读"), ("書", "书"), ("寫", "写"),
    ("讓", "让"), ("給", "给"), ("請", "请"), ("問", "问"), ("答", "答"), ("謝", "谢"), ("歡", "欢"),
    ("迎", "迎"), ("還", "还"), ("這", "这"), ("邊", "边"), ("遠", "远"), ("近", "近"), ("長", "长"),
    ("短", "短"), ("難", "难"), ("易", "易"), ("強", "强"), ("弱", "弱"), ("輕", "轻"), ("舊", "旧"),
    ("東", "东"), ("西", "西"), ("南", "南"), ("北", "北"), ("風", "风"), ("雲", "云"), ("電", "电"),
    ("腦", "脑"), ("軟", "软"), ("體", "体"), ("硬", "硬"), ("盤", "盘"), ("顯", "显"), ("卡", "卡"),
    ("驅", "驱"), ("動", "动"), ("環", "环"), ("境", "境"), ("變", "变"), ("量", "量"), ("參", "参"),
    ("數", "数"), ("函", "函"), ("數", "数"), ("協", "协"), ("議", "议"), ("權", "权"), ("限", "限"),
    ("證", "证"), ("書", "书"), ("密", "密"), ("鑰", "钥"), ("簽", "签"), ("名", "名"), ("驗", "验"),
    ("證", "证"), ("緩", "缓"), ("存", "存"), ("隊", "队"), ("列", "列"), ("鎖", "锁"), ("進", "进"),
    ("線", "线"), ("異", "异"), ("步", "步"), ("執", "执"), ("行", "行"), ("報", "报"), ("錯", "错"),
    ("日", "日"), ("誌", "志"), ("監", "监"), ("控", "控"), ("維", "维"), ("護", "护"), ("擴", "扩"),
    ("展", "展"), ("遷", "迁"), ("移", "移"), ("備", "备"), ("份", "份"), ("恢", "恢"), ("復", "复"),
    ("國", "国"), ("際", "际"), ("貿", "贸"), ("關", "关"), ("稅", "税"), ("匯", "汇"), ("率", "率"),
    ("報", "报"), ("關", "关"), ("物", "物"), ("流", "流"), ("倉", "仓"), ("儲", "储"), ("運", "运"),
    ("費", "费"), ("結", "结"), ("算", "算"), ("發", "发"), ("票", "票"), ("裝", "装"), ("箱", "箱"),
    ("提", "提"), ("單", "单"), ("樣", "样"), ("品", "品"), ("報", "报"), ("價", "价"), ("談", "谈"),
    ("判", "判"), ("簽", "签"), ("約", "约"), ("違", "违"), ("約", "约"), ("賠", "赔"), ("償", "偿"),
    ("險", "险"), ("責", "责"), ("任", "任"), ("義", "义"), ("務", "务"), ("條", "条"), ("款", "款"),
    ("與", "与"), ("並", "并"), ("且", "且"), ("或", "或"), ("者", "者"), ("卻", "却"), ("則", "则"),
    ("僅", "仅"), ("剛", "刚"), ("才", "才"), ("將", "将"), ("把", "把"), ("被", "被"), ("於", "于"),
    ("關", "关"), ("於", "于"), ("對", "对"), ("於", "于"), ("由", "由"), ("於", "于"), ("因", "因"),
    ("為", "为"), ("所", "所"), ("以", "以"), ("雖", "虽"), ("然", "然"), ("但", "但"), ("是", "是"),
    ("如", "如"), ("果", "果"), ("假", "假"), ("設", "设"), ("萬", "万"), ("一", "一"), ("除", "除"),
    ("非", "非"), ("否", "否"), ("則", "则"), ("既", "既"), ("然", "然"), ("那", "那"), ("麼", "么"),
    ("無", "无"), ("論", "论"), ("不", "不"), ("管", "管"), ("儘", "尽"), ("管", "管"), ("即", "即"),
    ("使", "使"), ("哪", "哪"), ("怕", "怕"), ("寧", "宁"), ("可", "可"), ("與", "与"), ("其", "其"),
    ("不", "不"), ("如", "如"), ("越", "越"), ("來", "来"), ("越", "越"), ("非", "非"), ("常", "常"),
    ("極", "极"), ("其", "其"), ("十", "十"), ("分", "分"), ("相", "相"), ("當", "当"), ("稍", "稍"),
    ("微", "微"), ("略", "略"), ("微", "微"), ("幾", "几"), ("乎", "乎"), ("差", "差"), ("點", "点"),
    ("總", "总"), ("算", "算"), ("終", "终"), ("於", "于"), ("畢", "毕"), ("竟", "竟"), ("到", "到"),
    ("底", "底"), ("究", "究"), ("竟", "竟"), ("難", "难"), ("道", "道"), ("莫", "莫"), ("非", "非"),
    ("簡", "简"), ("直", "直"), ("根", "根"), ("本", "本"), ("完", "完"), ("全", "全"), ("絕", "绝"),
    ("對", "对"), ("確", "确"), ("實", "实"), ("的", "的"), ("確", "确"), ("果", "果"), ("然", "然"),
    ("居", "居"), ("然", "然"), ("竟", "竟"), ("然", "然"), ("忽", "忽"), ("然", "然"), ("突", "突"),
    ("然", "然"), ("偶", "偶"), ("爾", "尔"), ("經", "经"), ("常", "常"), ("往", "往"), ("往", "往"),
    ("始", "始"), ("終", "终"), ("一", "一"), ("直", "直"), ("永", "永"), ("遠", "远"), ("暫", "暂"),
    ("時", "时"), ("立", "立"), ("刻", "刻"), ("馬", "马"), ("上", "上"), ("趕", "赶"), ("緊", "紧"),
    ("連", "连"), ("忙", "忙"), ("順", "顺"), ("便", "便"), ("特", "特"), ("意", "意"), ("故", "故"),
    ("意", "意"), ("專", "专"), ("門", "门"), ("親", "亲"), ("自", "自"), ("互", "互"), ("相", "相"),
    ("彼", "彼"), ("此", "此"), ("共", "共"), ("同", "同"), ("一", "一"), ("起", "起"), ("分", "分"),
    ("別", "别"), ("各", "各"), ("自", "自"), ("單", "单"), ("獨", "独"), ("額", "额"), ("外", "外"),
    ("另", "另"), ("外", "外"), ("此", "此"), ("外", "此"), ("除", "除"), ("此", "此"), ("之", "之"),
    ("外", "外"), ("總", "总"), ("而", "而"), ("言", "言"), ("之", "之"), ("換", "换"), ("句", "句"),
    ("話", "话"), ("說", "说"), ("舉", "举"), ("例", "例"), ("來", "来"), ("說", "说"), ("比", "比"),
    ("方", "方"), ("說", "说"), ("具", "具"), ("體", "体"), ("而", "而"), ("言", "言"), ("一", "一"),
    ("般", "般"), ("來", "来"), ("說", "说"), ("通", "通"), ("常", "常"), ("情", "情"), ("況", "况"),
    ("正", "正"), ("常", "常"), ("狀", "状"), ("態", "态"), ("實", "实"), ("際", "际"), ("效", "效"),
    ("果", "果"), ("明", "明"), ("顯", "显"), ("清", "清"), ("楚", "楚"), ("明", "明"), ("白", "白"),
    ("懂", "懂"), ("得", "得"), ("瞭", "了"), ("解", "解"), ("熟", "熟"), ("悉", "悉"), ("掌", "掌"),
    ("握", "握"), ("運", "运"), ("用", "用"), ("實", "实"), ("踐", "践"), ("經", "经"), ("驗", "验"),
    ("教", "教"), ("訓", "训"), ("啟", "启"), ("發", "发"), ("幫", "帮"), ("助", "助"), ("支", "支"),
    ("持", "持"), ("配", "配"), ("合", "合"), ("參", "参"), ("與", "与"), ("貢", "贡"), ("獻", "献"),
    ("價", "价"), ("值", "值"), ("意", "意"), ("義", "义"), ("影", "影"), ("響", "响"), ("作", "作"),
    ("用", "用"), ("關", "关"), ("鍵", "键"), ("核", "核"), ("心", "心"), ("重", "重"), ("點", "点"),
    ("難", "难"), ("點", "点"), ("痛", "痛"), ("點", "点"), ("亮", "亮"), ("點", "点"), ("特", "特"),
    ("點", "点"), ("優", "优"), ("點", "点"), ("缺", "缺"), ("點", "点"), ("弱", "弱"), ("點", "点"),
    ("盲", "盲"), ("點", "点"), ("誤", "误"), ("區", "区"), ("陷", "陷"), ("阱", "阱"), ("風", "风"),
    ("險", "险"), ("機", "机"), ("遇", "遇"), ("挑", "挑"), ("戰", "战"), ("突", "突"), ("破", "破"),
    ("創", "创"), ("新", "新"), ("升", "升"), ("級", "级"), ("轉", "转"), ("型", "型"), ("發", "发"),
    ("展", "展"), ("增", "增"), ("長", "长"), ("提", "提"), ("升", "升"), ("改", "改"), ("善", "善"),
    ("優", "优"), ("化", "化"), ("調", "调"), ("整", "整"), ("完", "完"), ("善", "善"), ("補", "补"),
    ("充", "充"), ("強", "强"), ("化", "化"), ("鞏", "巩"), ("固", "固"), ("維", "维"), ("持", "持"),
    ("穩", "稳"), ("定", "定"), ("持", "持"), ("續", "续"), ("連", "连"), ("續", "续"), ("斷", "断"),
    ("續", "续"), ("階", "阶"), ("段", "段"), ("步", "步"), ("驟", "骤"), ("環", "环"), ("節", "节"),
    ("流", "流"), ("程", "程"), ("體", "体"), ("系", "系"), ("框", "框"), ("架", "架"), ("結", "结"),
    ("構", "构"), ("模", "模"), ("式", "式"), ("策", "策"), ("略", "略"), ("方", "方"), ("案", "案"),
    ("計", "计"), ("劃", "划"), ("目", "目"), ("標", "标"), ("任", "任"), ("務", "务"), ("指", "指"),
    ("標", "标"), ("數", "数"), ("據", "据"), ("報", "报"), ("告", "告"), ("記", "记"), ("錄", "录"),
    ("檔", "档"), ("案", "案"), ("資", "资"), ("料", "料"), ("素", "素"), ("材", "材"), ("範", "范"),
    ("圍", "围"), ("領", "领"), ("域", "域"), ("行", "行"), ("業", "业"), ("市", "市"), ("場", "场"),
    ("渠", "渠"), ("道", "道"), ("平", "平"), ("臺", "台"), ("網", "网"), ("站", "站"), ("頁", "页"),
    ("面", "面"), ("視", "视"), ("窗", "窗"), ("選", "选"), ("單", "单"), ("圖", "图"), ("標", "标"),
    ("連", "连"), ("接", "接"), ("跳", "跳"), ("轉", "转"), ("刷", "刷"), ("新", "新"), ("載", "载"),
    ("入", "入"), ("登", "登"), ("錄", "录"), ("註", "注"), ("冊", "册"), ("退", "退"), ("出", "出"),
    ("設", "设"), ("計", "计"), ("開", "开"), ("發", "发"), ("編", "编"), ("譯", "译"), ("調", "调"),
    ("試", "试"), ("發", "发"), ("布", "布"), ("部", "部"), ("署", "署"), ("運", "运"), ("維", "维"),
    ("頭", "头"), ("腦", "脑"), ("風", "风"), ("暴", "暴"), ("邏", "逻"), ("輯", "辑"), ("思", "思"),
    ("維", "维"), ("認", "认"), ("知", "知"), ("觀", "观"), ("念", "念"), ("態", "态"), ("度", "度"),
    ("習", "习"), ("慣", "惯"), ("能", "能"), ("力", "力"), ("技", "技"), ("巧", "巧"), ("手", "手"),
    ("段", "段"), ("工", "工"), ("具", "具"), ("設", "设"), ("備", "备"), ("器", "器"), ("材", "材"),
    ("配", "配"), ("件", "件"), ("零", "零"), ("件", "件"), ("材", "材"), ("料", "料"), ("規", "规"),
    ("格", "格"), ("尺", "尺"), ("寸", "寸"), ("顏", "颜"), ("色", "色"), ("包", "包"), ("裝", "装"),
    ("庫", "库"), ("存", "存"), ("發", "发"), ("貨", "货"), ("收", "收"), ("貨", "货"), ("退", "退"),
    ("換", "换"), ("售", "售"), ("後", "后"), ("投", "投"), ("訴", "诉"), ("好", "好"), ("評", "评"),
    ("差", "差"), ("評", "评"), ("複", "复"), ("購", "购"), ("留", "留"), ("存", "存"), ("流", "流"),
    ("失", "失"), ("轉", "转"), ("化", "化"), ("點", "点"), ("擊", "击"), ("曝", "曝"), ("光", "光"),
    ("展", "展"), ("現", "现"), ("排", "排"), ("名", "名"), ("權", "权"), ("重", "重"), ("標", "标"),
    ("籤", "签"), ("屬", "属"), ("性", "性"), ("類", "类"), ("目", "目"), ("主", "主"), ("圖", "图"),
    ("詳", "详"), ("情", "情"), ("視", "视"), ("頻", "频"), ("直", "直"), ("播", "播"), ("短", "短"),
    ("視", "视"), ("頻", "频"), ("種", "种"), ("草", "草"), ("帶", "带"), ("貨", "货"), ("分", "分"),
    ("銷", "销"), ("代", "代"), ("發", "发"), ("批", "批"), ("發", "发"), ("零", "零"), ("售", "售"),
    ("拿", "拿"), ("樣", "样"), ("起", "起"), ("批", "批"), ("量", "量"), ("報", "报"), ("價", "价"),
    ("階", "阶"), ("梯", "梯"), ("折", "折"), ("扣", "扣"), ("優", "优"), ("惠", "惠"), ("券", "券"),
    ("滿", "满"), ("減", "减"), ("包", "包"), ("郵", "邮"), ("運", "运"), ("費", "费"), ("險", "险"),
    ("誠", "诚"), ("信", "信"), ("通", "通"), ("實", "实"), ("力", "力"), ("商", "商"), ("家", "家"),
    ("超", "超"), ("級", "级"), ("工", "工"), ("廠", "厂"), ("鎮", "镇"), ("之", "之"), ("寶", "宝"),
    ("金", "金"), ("冠", "冠"), ("鑽", "钻"), ("星", "星"), ("級", "级"), ("勳", "勋"), ("章", "章"),
    ("響", "响"), ("應", "应"), ("回", "回"), ("復", "复"), ("率", "率"), ("糾", "纠"), ("紛", "纷"),
    ("違", "违"), ("規", "规"), ("扣", "扣"), ("分", "分"), ("處", "处"), ("罰", "罚"), ("申", "申"),
    ("訴", "诉"), ("診", "诊"), ("斷", "断"), ("體", "体"), ("檢", "检"), ("優", "优"), ("化", "化"),
    ("詞", "词"), ("根", "根"), ("長", "长"), ("尾", "尾"), ("熱", "热"), ("搜", "搜"), ("飆", "飙"),
    ("升", "升"), ("藍", "蓝"), ("海", "海"), ("紅", "红"), ("海", "海"), ("細", "细"), ("分", "分"),
    ("賽", "赛"), ("道", "道"), ("爆", "爆"), ("款", "款"), ("潛", "潜"), ("力", "力"), ("滯", "滞"),
    ("銷", "销"), ("動", "动"), ("銷", "销"), ("破", "破"), ("零", "零"), ("衝", "冲"), ("量", "量"),
    ("穩", "稳"), ("量", "量"), ("投", "投"), ("產", "产"), ("比", "比"), ("預", "预"), ("算", "算"),
    ("出", "出"), ("價", "价"), ("溢", "溢"), ("價", "价"), ("人", "人"), ("群", "群"), ("畫", "画"),
    ("像", "像"), ("精", "精"), ("準", "准"), ("獲", "获"), ("客", "客"), ("全", "全"), ("站", "站"),
    ("推", "推"), ("廣", "广"), ("營", "营"), ("銷", "销"), ("活", "活"), ("動", "动"), ("專", "专"),
    ("場", "场"), ("報", "报"), ("名", "名"), ("審", "审"), ("核", "核"), ("蓄", "蓄"), ("水", "水"),
    ("爆", "爆"), ("發", "发"), ("返", "返"), ("場", "场"), ("復", "复"), ("盤", "盘"),
    ("裡", "里"), ("裏", "里"), ("後", "后"), ("發", "发"), ("鬥", "斗"), ("膽", "胆"), ("盡", "尽"),
    ("張", "张"), ("備", "备"), ("細", "细"), ("緻", "致"), ("剛", "刚"), ("開", "开"), ("賣", "卖"),
    ("體", "体"), ("觸", "触"), ("電", "电"), ("廠", "厂"), ("無", "无"), ("謂", "谓"), ("證", "证"),
    ("著", "着"), ("揹", "背"), ("邊", "边"), ("學", "学"), ("東", "东"), ("診", "诊"), ("斷", "断"),
    ("經", "经"), ("師", "师"), ("說", "说"), ("個", "个"), ("內", "内"), ("當", "当"), ("問", "问"),
    ("採", "采"), ("購", "购"), ("夠", "够"), ("賬", "账"), ("對", "对"), ("裡", "里"), ("辦", "办"),
    ("讓", "让"), ("過", "过"), ("徹", "彻"), ("應", "应"), ("該", "该"), ("麼", "么"), ("證", "证"),
    ("會", "会"), ("給", "给"), ("們", "们"), ("準", "准"), ("備", "备"), ("兩", "两"), ("產", "产"),
    ("詳", "详"), ("細", "细"), ("標", "标"), ("準", "准"), ("規", "规"), ("則", "则"), ("鋪", "铺"),
    ("進", "进"), ("處", "处"), ("階", "阶"), ("層", "层"), ("級", "级"), ("別", "别"), ("類", "类"),
    ("塊", "块"), ("點", "点"), ("線", "线"), ("網", "网"), ("頁", "页"), ("圖", "图"), ("片", "片"),
    ("視", "视"), ("頻", "频"), ("語", "语"), ("詞", "词"), ("彙", "汇"), ("句", "句"), ("段", "段"),
    ("篇", "篇"), ("章", "章"), ("節", "节"), ("課", "课"), ("題", "题"), ("目", "目"), ("標", "标"),
    ("籤", "签"), ("鏈", "链"), ("接", "接"), ("導", "导"), ("入", "入"), ("導", "导"), ("出", "出"),
    ("陳", "陈"), ("員", "员"), ("礎", "础"), ("鄭", "郑"), ("劉", "刘"), ("趙", "赵"), ("黃", "黄"),
    ("楊", "杨"), ("蘇", "苏"), ("許", "许"), ("韓", "韩"), ("馮", "冯"), ("鄧", "邓"), ("蕭", "萧"),
    ("葉", "叶"), ("盧", "卢"), ("蔣", "蒋"), ("賈", "贾"), ("閻", "阎"), ("餘", "余"), ("顧", "顾"),
    ("鍾", "钟"), ("陸", "陆"), ("湯", "汤"), ("團", "团"), ("園", "园"), ("圓", "圆"), ("館", "馆"),
    ("飯", "饭"), ("飲", "饮"), ("飾", "饰"), ("餅", "饼"), ("髮", "发"), ("鬧", "闹"), ("鬱", "郁"),
    ("魚", "鱼"), ("鮮", "鲜"), ("鳥", "鸟"), ("雞", "鸡"), ("麗", "丽"), ("麥", "麦"), ("麵", "面"),
    ("黨", "党"), ("齒", "齿"), ("龍", "龙"), ("龜", "龟"), ("買", "买"), ("賣", "卖"), ("實", "实"),
    ("體", "体"), ("驗", "验"), ("證", "证"), ("據", "据"), ("數", "数"), ("號", "号"), ("碼", "码"),
    ("廳", "厅"), ("歷", "历"), ("曆", "历"), ("壓", "压"), ("厭", "厌"), ("廁", "厕"), ("廂", "厢"),
    ("廈", "厦"), ("廚", "厨"), ("廝", "厮"), ("縣", "县"), ("叄", "叁"), ("雙", "双"), ("發", "发"),
    ("變", "变"), ("敘", "叙"), ("疊", "叠"), ("隻", "只"), ("臺", "台"), ("葉", "叶"), ("號", "号"),
    ("嘆", "叹"), ("籲", "吁"), ("嚇", "吓"), ("呂", "吕"), ("嗎", "吗"), ("噸", "吨"), ("聽", "听"),
    ("啟", "启"), ("吳", "吴"), ("唚", "吣"), ("吶", "呐"), ("嘔", "呕"), ("呶", "呶"), ("唄", "呗"),
    ("唸", "念"), ("嗆", "呛"), ("嗇", "啬"), ("囀", "啭"), ("囁", "嗫"), ("囂", "嚣"), ("囑", "嘱"),
)

_TRAD_TRANS_TABLE = str.maketrans({k: v for k, v in _TRAD_TO_SIMP_PAIRS if k != v and len(k) == 1 and len(v) == 1})

_STUTTER_RE = re.compile(r"\b(那个|就是|然后|这个)\s*\1\b|(那个|就是|然后|这个)\2+")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


@dataclass(frozen=True)
class HomophoneRule:
    wrong: str
    canonical: str
    context_keywords: tuple[str, ...]
    require_visual_or_context: bool
    reason: str


@dataclass(frozen=True)
class DomainConfig:
    domain_id: str
    display_name: str
    description: str
    default_tags: tuple[str, ...]
    prefer_visual_for_tables_and_ui: bool
    max_quiz_core_topics: int
    max_quiz_items: int
    require_explicit_unverified_platform_rule_warning: bool
    canonical_terms: tuple[str, ...]
    homophone_rules: tuple[HomophoneRule, ...]


@dataclass(frozen=True)
class VerifiedTermOverride:
    """Explicit visual or contextual correction confirmed from a keyframe or domain check."""

    wrong_phrase: str
    corrected_phrase: str
    reason: str
    supporting_evidence: str  # e.g. "frames/frame_0003_000215000ms.jpg" or "context: segments 2..15"
    confidence_status: str = "visual_confirmed"  # "visual_confirmed" | "context_confirmed" | "unverified_retained_original"
    segment_indices: tuple[int, ...] | None = None
    apply_replacement: bool = True


def load_domain_config(domain_id: str, domains_dir: Path) -> DomainConfig:
    """Load and validate ``config/domains/<domain_id>.toml`` without hardcoded domain logic."""
    validate_single_segment_name(domain_id)
    toml_path = domains_dir / f"{domain_id}.toml"
    if not toml_path.is_file() or is_reparse_point(toml_path):
        raise FileNotFoundError(f"Domain configuration not found or unsafe: {toml_path}")

    with toml_path.open("rb") as fh:
        raw = tomllib.load(fh)

    prefs = raw.get("extraction_preferences") or {}
    rules_out: list[HomophoneRule] = []
    for r in raw.get("homophone_rules") or []:
        if not isinstance(r, dict):
            continue
        wrong = str(r.get("wrong") or "").strip()
        canon = str(r.get("canonical") or "").strip()
        if not wrong or not canon:
            continue
        rules_out.append(
            HomophoneRule(
                wrong=wrong,
                canonical=canon,
                context_keywords=tuple(str(k).strip() for k in (r.get("context_keywords") or []) if str(k).strip()),
                require_visual_or_context=bool(r.get("require_visual_or_context", True)),
                reason=str(r.get("reason") or f"同音候选 {wrong} -> {canon}"),
            )
        )

    return DomainConfig(
        domain_id=str(raw.get("domain_id") or domain_id).strip(),
        display_name=str(raw.get("display_name") or domain_id).strip(),
        description=str(raw.get("description") or "").strip(),
        default_tags=tuple(str(t).strip() for t in (raw.get("default_tags") or []) if str(t).strip()),
        prefer_visual_for_tables_and_ui=bool(prefs.get("prefer_visual_for_tables_and_ui", True)),
        max_quiz_core_topics=min(2, max(1, int(prefs.get("max_quiz_core_topics", 2)))),
        max_quiz_items=min(3, max(1, int(prefs.get("max_quiz_items", 3)))),
        require_explicit_unverified_platform_rule_warning=bool(
            prefs.get("require_explicit_unverified_platform_rule_warning", True)
        ),
        canonical_terms=tuple(
            str(t).strip()
            for t in (raw.get("canonical_terms") or prefs.get("canonical_terms") or [])
            if str(t).strip()
        ),
        homophone_rules=tuple(rules_out),
    )


def normalize_chinese_script_and_punctuation(text: str) -> tuple[str, bool]:
    """Convert Traditional Chinese characters to Simplified, normalize CJK punctuation & stutters."""
    converted = text.translate(_TRAD_TRANS_TABLE)
    script_changed = converted != text

    # Normalize ASCII comma between CJK characters to Chinese comma & collapse spaces
    punct = re.sub(r"(?<=[\u4e00-\u9fff]),(?=[\u4e00-\u9fff])", "，", converted)
    punct = re.sub(r"(?<=[\u4e00-\u9fff])\?(?=[\u4e00-\u9fff]|$)", "？", punct)
    punct = _STUTTER_RE.sub(lambda m: m.group(1) or m.group(2) or "", punct)
    punct = _MULTI_SPACE_RE.sub(" ", punct).strip()
    return punct, script_changed


def normalize_transcript_with_domain(
    *,
    raw_transcript_path: Path,
    domain_config: DomainConfig,
    visual_frame_texts: dict[str, str] | None = None,
    verified_overrides: list[VerifiedTermOverride] | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Produce ``(normalized_transcript_dict, correction_log_dict)`` without modifying ``raw_transcript_path``."""
    if not raw_transcript_path.is_file() or is_reparse_point(raw_transcript_path):
        raise FileNotFoundError(f"Raw transcript.json missing or unsafe: {raw_transcript_path}")

    sha_before = compute_sha256(raw_transcript_path)
    raw_payload = json.loads(raw_transcript_path.read_text(encoding="utf-8"))
    raw_segments = raw_payload.get("segments") or []

    visual_corpus = visual_frame_texts or {}
    combined_visual_text = "\n".join(visual_corpus.values())
    overrides = verified_overrides or []

    # Build corpus-level window context for checking co-occurrence keywords safely
    simplified_corpus_lines: list[str] = []
    for seg in raw_segments:
        norm_line, _ = normalize_chinese_script_and_punctuation(str(seg.get("text") or ""))
        simplified_corpus_lines.append(norm_line)

    normalized_segments: list[dict[str, object]] = []
    correction_entries: list[dict[str, object]] = []
    detected_domain_terms: set[str] = set()
    security_flags: set[str] = set()

    for idx, seg in enumerate(raw_segments):
        st_ms = int(seg["start_ms"])
        en_ms = int(seg["end_ms"])
        ts_hms = format_ms_to_hms(st_ms)
        raw_text = str(seg.get("text") or "")

        # 0. Security sanitization on untrusted raw subtitle text
        sec_out = scan_and_sanitize_untrusted_text(raw_text)
        working_text = sec_out.sanitized_text
        if sec_out.had_security_findings:
            for flag in (*sec_out.redacted_credentials, *sec_out.prompt_injection_flags):
                security_flags.add(flag)
            correction_entries.append(
                {
                    "segment_id": idx,
                    "start_ms": st_ms,
                    "end_ms": en_ms,
                    "timestamp_hms": ts_hms,
                    "original_text": "<UNTRUSTED_OR_SENSITIVE_TEXT_REDACTED>",
                    "corrected_text": working_text,
                    "applied": True,
                    "reason": "Untrusted media security filter (credential redaction / prompt-injection isolation)",
                    "supporting_evidence": f"security_filter:{','.join((*sec_out.redacted_credentials, *sec_out.prompt_injection_flags))}",
                    "confidence_status": "security_enforced",
                }
            )

        # 1. Script (Traditional -> Simplified) & punctuation normalization
        simp_text, had_trad = normalize_chinese_script_and_punctuation(working_text)
        if had_trad:
            correction_entries.append(
                {
                    "segment_id": idx,
                    "start_ms": st_ms,
                    "end_ms": en_ms,
                    "timestamp_hms": ts_hms,
                    "original_text": working_text,
                    "corrected_text": simp_text,
                    "applied": True,
                    "reason": "简繁中文字符标准化（Whisper分段解码繁体漂移归一）",
                    "supporting_evidence": "deterministic_zh_hant_to_hans_map",
                    "confidence_status": "deterministic_script_normalization",
                }
            )
        cur_text = simp_text

        # 2. Explicit visual/curated overrides (highest precision)
        handled_wrong_phrases: set[str] = set()
        for ov in overrides:
            if ov.segment_indices is not None and idx not in ov.segment_indices:
                continue
            wrong_norm, _ = normalize_chinese_script_and_punctuation(ov.wrong_phrase)
            target_phrase = wrong_norm if wrong_norm in cur_text else (ov.wrong_phrase if ov.wrong_phrase in cur_text else None)
            if target_phrase is None:
                continue
            handled_wrong_phrases.add(wrong_norm)
            handled_wrong_phrases.add(ov.wrong_phrase)
            if ov.apply_replacement and ov.confidence_status != "unverified_retained_original":
                before_ov = cur_text
                cur_text = cur_text.replace(target_phrase, ov.corrected_phrase)
                correction_entries.append(
                    {
                        "segment_id": idx,
                        "start_ms": st_ms,
                        "end_ms": en_ms,
                        "timestamp_hms": ts_hms,
                        "original_text": before_ov,
                        "corrected_text": cur_text,
                        "applied": True,
                        "reason": ov.reason,
                        "supporting_evidence": ov.supporting_evidence,
                        "confidence_status": ov.confidence_status,
                    }
                )
            else:
                # Insufficient evidence -> preserve original text and flag as unverified!
                correction_entries.append(
                    {
                        "segment_id": idx,
                        "start_ms": st_ms,
                        "end_ms": en_ms,
                        "timestamp_hms": ts_hms,
                        "original_text": cur_text,
                        "corrected_text": cur_text,
                        "candidate_term": ov.corrected_phrase,
                        "applied": False,
                        "reason": f"{ov.reason}（证据不足，保留原始字幕文本并标记存疑）",
                        "supporting_evidence": ov.supporting_evidence,
                        "confidence_status": "unverified_retained_original",
                    }
                )

        # 3. Domain TOML candidate homophone detection
        win_lo = max(0, idx - 5)
        win_hi = min(len(simplified_corpus_lines), idx + 6)
        local_window_text = " ".join(simplified_corpus_lines[win_lo:win_hi])

        for rule in domain_config.homophone_rules:
            rule_wrong_norm, _ = normalize_chinese_script_and_punctuation(rule.wrong)
            if rule_wrong_norm in handled_wrong_phrases or rule.wrong in handled_wrong_phrases:
                continue
            match_token = rule_wrong_norm if rule_wrong_norm in cur_text else (rule.wrong if rule.wrong in cur_text else None)
            if match_token is None:
                continue

            # Check visual slide confirmation first!
            matching_frames = [
                fp for fp, ftxt in visual_corpus.items() if rule.canonical in ftxt
            ]
            matched_ctx_kws = [kw for kw in rule.context_keywords if kw in local_window_text]

            if matching_frames:
                before_r = cur_text
                cur_text = cur_text.replace(match_token, rule.canonical)
                correction_entries.append(
                    {
                        "segment_id": idx,
                        "start_ms": st_ms,
                        "end_ms": en_ms,
                        "timestamp_hms": ts_hms,
                        "original_text": before_r,
                        "corrected_text": cur_text,
                        "applied": True,
                        "reason": f"{rule.reason}（经关键帧课件文字交叉核验确认）",
                        "supporting_evidence": f"visual_frames:{','.join(matching_frames[:3])}",
                        "confidence_status": "visual_confirmed",
                    }
                )
            elif len(matched_ctx_kws) >= 2 and not combined_visual_text:
                # Strong multi-keyword local context when no visual OCR/frame text map was provided
                before_r = cur_text
                cur_text = cur_text.replace(match_token, rule.canonical)
                correction_entries.append(
                    {
                        "segment_id": idx,
                        "start_ms": st_ms,
                        "end_ms": en_ms,
                        "timestamp_hms": ts_hms,
                        "original_text": before_r,
                        "corrected_text": cur_text,
                        "applied": True,
                        "reason": f"{rule.reason}（局部上下文多关键词共现支撑：{','.join(matched_ctx_kws)}）",
                        "supporting_evidence": f"local_context_keywords:{','.join(matched_ctx_kws)}",
                        "confidence_status": "context_corroborated",
                    }
                )
            else:
                # Task C strict rule: do NOT silently guess; retain original text and mark unverified!
                correction_entries.append(
                    {
                        "segment_id": idx,
                        "start_ms": st_ms,
                        "end_ms": en_ms,
                        "timestamp_hms": ts_hms,
                        "original_text": cur_text,
                        "corrected_text": cur_text,
                        "candidate_term": rule.canonical,
                        "applied": False,
                        "reason": f"检测到疑似同音候选“{match_token} -> {rule.canonical}”，但缺乏画面或充分上下文证据，按规范保留原文并标记存疑",
                        "supporting_evidence": "insufficient_visual_or_context_evidence",
                        "confidence_status": "unverified_retained_original",
                    }
                )

        for term in domain_config.canonical_terms:
            if term in cur_text:
                detected_domain_terms.add(term)

        normalized_segments.append(
            {
                "segment_id": idx,
                "start_ms": st_ms,
                "end_ms": en_ms,
                "timestamp_hms": ts_hms,
                "raw_text": working_text,
                "normalized_text": cur_text,
                "was_modified": cur_text != raw_text,
                "language": seg.get("language") or raw_payload.get("language") or "zh",
                "transcript_source": seg.get("transcript_source") or raw_payload.get("transcript_source") or "unknown",
            }
        )

    sha_after = compute_sha256(raw_transcript_path)
    if sha_after != sha_before:
        raise RuntimeError("CRITICAL INVARIANT VIOLATION: raw transcript.json was modified during normalization!")

    normalized_doc: dict[str, object] = {
        "schema_version": 1,
        "raw_transcript_sha256": sha_before,
        "raw_transcript_unmodified": True,
        "domain_id": domain_config.domain_id,
        "language": raw_payload.get("language") or "zh",
        "transcript_source": raw_payload.get("transcript_source") or "unknown",
        "segment_count": len(normalized_segments),
        "modified_segment_count": sum(1 for s in normalized_segments if s["was_modified"]),
        "detected_domain_terms": sorted(detected_domain_terms),
        "security_flags": sorted(security_flags),
        "segments": normalized_segments,
    }

    applied_count = sum(1 for c in correction_entries if c.get("applied") is True)
    retained_unverified_count = sum(1 for c in correction_entries if c.get("applied") is False)
    correction_log: dict[str, object] = {
        "schema_version": 1,
        "domain_id": domain_config.domain_id,
        "raw_transcript_sha256": sha_before,
        "total_events": len(correction_entries),
        "applied_corrections_count": applied_count,
        "unverified_retained_count": retained_unverified_count,
        "entries": correction_entries,
    }
    return normalized_doc, correction_log
