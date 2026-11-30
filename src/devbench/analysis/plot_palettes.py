"""Shared explicit scientific display encodings; no analysis or threshold defaults."""
from __future__ import annotations

from collections import Counter
import math
import numbers

OKABE_ITO = ("#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00", "#F0E442", "#000000")
SHAPES = ("o", "s", "^", "D", "p", "h", "*", "P")
PLOTLY_SHAPES = ("circle", "square", "triangle-up", "diamond", "pentagon", "hexagon", "star", "cross")
OTHER_COLOR = "#9E9E9E"
OTHER_LABEL = "Other"
NEUTRAL_SLATE = "#64748B"
NEUTRAL_LIGHT = "#D1D5DB"

SEQUENTIAL_PALETTES = frozenset({"viridis", "cividis", "batlow", "magma"})
DIVERGING_PALETTES = frozenset({"vik", "roma", "RdBu_r", "coolwarm"})
PALETTES = set(SEQUENTIAL_PALETTES | DIVERGING_PALETTES)

PALETTE_ALIASES = {
    "diverging": "RdBu_r",
    "sequential": "viridis",
    "okabe_ito": "OkabeIto",
    "okabeito": "OkabeIto",
    "OkabeIto": "OkabeIto",
    "bluewhitered": "RdBu_r",
    "bluered": "RdBu_r",
    "rdbu_r": "RdBu_r",
    "RdBu_r": "RdBu_r",
    "coolwarm": "coolwarm",
    "viridis": "viridis",
    "cividis": "cividis",
    "magma": "magma",
    "batlow": "batlow",
    "vik": "vik",
    "roma": "roma",
}

CRAMERI_LUT_PROVENANCE = {
    "source": "Fabio Crameri Scientific colour maps v8.0 via callumrollo/cmcrameri",
    "doi": "10.5281/zenodo.8035877",
    "commit_sha": "87197e141a2c451691ec53fadc6da4d017f79a4c",
    "palettes": ("batlow", "vik", "roma"),
}

LUT = {
    "viridis": (
        "#440154", "#440256", "#450457", "#450559", "#46075a", "#46085c", "#460a5d", "#460b5e",
        "#470d60", "#470e61", "#471063", "#471164", "#471365", "#481467", "#481668", "#481769",
        "#48186a", "#481a6c", "#481b6d", "#481c6e", "#481d6f", "#481f70", "#482071", "#482173",
        "#482374", "#482475", "#482576", "#482677", "#482878", "#482979", "#472a7a", "#472c7a",
        "#472d7b", "#472e7c", "#472f7d", "#46307e", "#46327e", "#46337f", "#463480", "#453581",
        "#453781", "#453882", "#443983", "#443a83", "#443b84", "#433d84", "#433e85", "#423f85",
        "#424086", "#424186", "#414287", "#414487", "#404588", "#404688", "#3f4788", "#3f4889",
        "#3e4989", "#3e4a89", "#3e4c8a", "#3d4d8a", "#3d4e8a", "#3c4f8a", "#3c508b", "#3b518b",
        "#3b528b", "#3a538b", "#3a548c", "#39558c", "#39568c", "#38588c", "#38598c", "#375a8c",
        "#375b8d", "#365c8d", "#365d8d", "#355e8d", "#355f8d", "#34608d", "#34618d", "#33628d",
        "#33638d", "#32648e", "#32658e", "#31668e", "#31678e", "#31688e", "#30698e", "#306a8e",
        "#2f6b8e", "#2f6c8e", "#2e6d8e", "#2e6e8e", "#2e6f8e", "#2d708e", "#2d718e", "#2c718e",
        "#2c728e", "#2c738e", "#2b748e", "#2b758e", "#2a768e", "#2a778e", "#2a788e", "#29798e",
        "#297a8e", "#297b8e", "#287c8e", "#287d8e", "#277e8e", "#277f8e", "#27808e", "#26818e",
        "#26828e", "#26828e", "#25838e", "#25848e", "#25858e", "#24868e", "#24878e", "#23888e",
        "#23898e", "#238a8d", "#228b8d", "#228c8d", "#228d8d", "#218e8d", "#218f8d", "#21908d",
        "#21918c", "#20928c", "#20928c", "#20938c", "#1f948c", "#1f958b", "#1f968b", "#1f978b",
        "#1f988b", "#1f998a", "#1f9a8a", "#1e9b8a", "#1e9c89", "#1e9d89", "#1f9e89", "#1f9f88",
        "#1fa088", "#1fa188", "#1fa187", "#1fa287", "#20a386", "#20a486", "#21a585", "#21a685",
        "#22a785", "#22a884", "#23a983", "#24aa83", "#25ab82", "#25ac82", "#26ad81", "#27ad81",
        "#28ae80", "#29af7f", "#2ab07f", "#2cb17e", "#2db27d", "#2eb37c", "#2fb47c", "#31b57b",
        "#32b67a", "#34b679", "#35b779", "#37b878", "#38b977", "#3aba76", "#3bbb75", "#3dbc74",
        "#3fbc73", "#40bd72", "#42be71", "#44bf70", "#46c06f", "#48c16e", "#4ac16d", "#4cc26c",
        "#4ec36b", "#50c46a", "#52c569", "#54c568", "#56c667", "#58c765", "#5ac864", "#5cc863",
        "#5ec962", "#60ca60", "#63cb5f", "#65cb5e", "#67cc5c", "#69cd5b", "#6ccd5a", "#6ece58",
        "#70cf57", "#73d056", "#75d054", "#77d153", "#7ad151", "#7cd250", "#7fd34e", "#81d34d",
        "#84d44b", "#86d549", "#89d548", "#8bd646", "#8ed645", "#90d743", "#93d741", "#95d840",
        "#98d83e", "#9bd93c", "#9dd93b", "#a0da39", "#a2da37", "#a5db36", "#a8db34", "#aadc32",
        "#addc30", "#b0dd2f", "#b2dd2d", "#b5de2b", "#b8de29", "#bade28", "#bddf26", "#c0df25",
        "#c2df23", "#c5e021", "#c8e020", "#cae11f", "#cde11d", "#d0e11c", "#d2e21b", "#d5e21a",
        "#d8e219", "#dae319", "#dde318", "#dfe318", "#e2e418", "#e5e419", "#e7e419", "#eae51a",
        "#ece51b", "#efe51c", "#f1e51d", "#f4e61e", "#f6e620", "#f8e621", "#fbe723", "#fde725",
    ),
    "cividis": (
        "#00224e", "#00234f", "#002451", "#002553", "#002554", "#002656", "#002758", "#002859",
        "#00285b", "#00295d", "#002a5f", "#002a61", "#002b62", "#002c64", "#002c66", "#002d68",
        "#002e6a", "#002e6c", "#002f6d", "#00306f", "#003070", "#003170", "#003171", "#013271",
        "#053371", "#083370", "#0c3470", "#0f3570", "#123570", "#143670", "#163770", "#18376f",
        "#1a386f", "#1c396f", "#1e3a6f", "#203a6f", "#213b6e", "#233c6e", "#243c6e", "#263d6e",
        "#273e6e", "#293f6e", "#2a3f6d", "#2b406d", "#2d416d", "#2e416d", "#2f426d", "#31436d",
        "#32436d", "#33446d", "#34456c", "#35456c", "#36466c", "#38476c", "#39486c", "#3a486c",
        "#3b496c", "#3c4a6c", "#3d4a6c", "#3e4b6c", "#3f4c6c", "#404c6c", "#414d6c", "#424e6c",
        "#434e6c", "#444f6c", "#45506c", "#46516c", "#47516c", "#48526c", "#49536c", "#4a536c",
        "#4b546c", "#4c556c", "#4d556c", "#4e566c", "#4f576c", "#50576c", "#51586d", "#52596d",
        "#535a6d", "#545a6d", "#555b6d", "#555c6d", "#565c6d", "#575d6d", "#585e6d", "#595e6e",
        "#5a5f6e", "#5b606e", "#5c616e", "#5d616e", "#5e626e", "#5e636f", "#5f636f", "#60646f",
        "#61656f", "#62656f", "#636670", "#646770", "#656870", "#656870", "#666970", "#676a71",
        "#686a71", "#696b71", "#6a6c71", "#6b6d72", "#6c6d72", "#6c6e72", "#6d6f72", "#6e6f73",
        "#6f7073", "#707173", "#717274", "#727274", "#727374", "#737475", "#747475", "#757575",
        "#767676", "#777776", "#777777", "#787877", "#797977", "#7a7a78", "#7b7a78", "#7c7b78",
        "#7d7c78", "#7e7c78", "#7e7d78", "#7f7e78", "#807f78", "#817f78", "#828079", "#838179",
        "#848279", "#858279", "#868379", "#878478", "#888578", "#898578", "#8a8678", "#8b8778",
        "#8c8878", "#8d8878", "#8e8978", "#8f8a78", "#908b78", "#918b78", "#928c78", "#928d78",
        "#938e78", "#948e77", "#958f77", "#969077", "#979177", "#989277", "#999277", "#9a9376",
        "#9b9476", "#9c9576", "#9d9576", "#9e9676", "#9f9775", "#a09875", "#a19975", "#a29975",
        "#a39a74", "#a49b74", "#a59c74", "#a69c74", "#a79d73", "#a89e73", "#a99f73", "#aaa073",
        "#aba072", "#aca172", "#ada272", "#aea371", "#afa471", "#b0a571", "#b1a570", "#b3a670",
        "#b4a76f", "#b5a86f", "#b6a96f", "#b7a96e", "#b8aa6e", "#b9ab6d", "#baac6d", "#bbad6d",
        "#bcae6c", "#bdae6c", "#beaf6b", "#bfb06b", "#c0b16a", "#c1b26a", "#c2b369", "#c3b369",
        "#c4b468", "#c5b568", "#c6b667", "#c7b767", "#c8b866", "#c9b965", "#cbb965", "#ccba64",
        "#cdbb63", "#cebc63", "#cfbd62", "#d0be62", "#d1bf61", "#d2c060", "#d3c05f", "#d4c15f",
        "#d5c25e", "#d6c35d", "#d7c45c", "#d9c55c", "#dac65b", "#dbc75a", "#dcc859", "#ddc858",
        "#dec958", "#dfca57", "#e0cb56", "#e1cc55", "#e2cd54", "#e4ce53", "#e5cf52", "#e6d051",
        "#e7d150", "#e8d24f", "#e9d34e", "#ead34c", "#ebd44b", "#edd54a", "#eed649", "#efd748",
        "#f0d846", "#f1d945", "#f2da44", "#f3db42", "#f5dc41", "#f6dd3f", "#f7de3e", "#f8df3c",
        "#f9e03a", "#fbe138", "#fce236", "#fde334", "#fee434", "#fee535", "#fee636", "#fee838",
    ),
    "batlow": (
        "#011959", "#021b59", "#031c5a", "#041e5a", "#051f5a", "#06215b", "#07225b", "#07245b",
        "#08255b", "#09275c", "#0a285c", "#0a2a5c", "#0b2b5c", "#0b2d5d", "#0c2e5d", "#0c2f5d",
        "#0d315d", "#0d325e", "#0d335e", "#0e355e", "#0e365e", "#0e375e", "#0f385f", "#0f395f",
        "#0f3b5f", "#0f3c5f", "#103d5f", "#103e5f", "#103f60", "#104060", "#114160", "#114260",
        "#114360", "#114460", "#124561", "#124661", "#124761", "#124861", "#134961", "#134a61",
        "#134b61", "#144c62", "#144d62", "#144e62", "#154f62", "#154f62", "#165062", "#165162",
        "#175262", "#175362", "#185462", "#185562", "#195662", "#195762", "#1a5762", "#1b5862",
        "#1b5962", "#1c5a62", "#1d5b62", "#1e5c62", "#1e5d62", "#1f5d61", "#205e61", "#215f61",
        "#226061", "#236060", "#246160", "#256260", "#26635f", "#27635f", "#28645f", "#2a655e",
        "#2b655e", "#2c665d", "#2d675d", "#2f675c", "#30685c", "#31695b", "#33695a", "#346a5a",
        "#356a59", "#376b58", "#386c58", "#3a6c57", "#3b6d56", "#3c6d56", "#3e6e55", "#3f6e54",
        "#416f53", "#426f52", "#447052", "#457051", "#477150", "#48714f", "#4a724e", "#4c724d",
        "#4d734d", "#4f734c", "#50744b", "#52744a", "#537549", "#557548", "#577647", "#587646",
        "#5a7745", "#5b7745", "#5d7844", "#5f7843", "#607942", "#627941", "#637a40", "#657a3f",
        "#677b3e", "#687b3e", "#6a7b3d", "#6c7c3c", "#6d7c3b", "#6f7d3a", "#717d39", "#737e38",
        "#747e38", "#767f37", "#787f36", "#798035", "#7b8034", "#7d8134", "#7f8133", "#818232",
        "#828231", "#848331", "#868330", "#88842f", "#8a842f", "#8c852e", "#8e852e", "#8f862d",
        "#91862d", "#93872c", "#95872c", "#97882c", "#99882c", "#9b892b", "#9d892b", "#9f892b",
        "#a18a2b", "#a38a2c", "#a58b2c", "#a78b2c", "#a98c2c", "#ab8c2d", "#ad8c2d", "#af8d2e",
        "#b18d2f", "#b38e2f", "#b58e30", "#b78e31", "#b98f32", "#bb8f33", "#bd8f34", "#be9035",
        "#c09036", "#c29037", "#c49138", "#c6913a", "#c8913b", "#ca923c", "#cb923e", "#cd923f",
        "#cf9340", "#d19342", "#d29343", "#d49445", "#d69446", "#d89448", "#d9954a", "#db954b",
        "#dd954d", "#de964f", "#e09651", "#e19752", "#e39754", "#e49756", "#e69858", "#e7985a",
        "#e9995c", "#ea995e", "#eb9a60", "#ed9a62", "#ee9b64", "#ef9b67", "#f09c69", "#f19d6b",
        "#f29d6d", "#f39e70", "#f49f72", "#f59f74", "#f6a077", "#f7a179", "#f8a17b", "#f8a27e",
        "#f9a380", "#f9a382", "#faa485", "#faa587", "#fba689", "#fba68c", "#fca78e", "#fca890",
        "#fca993", "#fca995", "#fdaa97", "#fdab9a", "#fdac9c", "#fdac9e", "#fdada0", "#fdaea2",
        "#fdafa5", "#fdafa7", "#fdb0a9", "#fdb1ab", "#fdb2ad", "#fdb2af", "#fdb3b1", "#fdb4b4",
        "#fdb4b6", "#fdb5b8", "#fdb6ba", "#fdb7bc", "#fdb7be", "#fdb8c0", "#fdb9c2", "#fdbac4",
        "#fdbac7", "#fdbbc9", "#fdbccb", "#fdbccd", "#fcbdcf", "#fcbed1", "#fcbfd3", "#fcbfd6",
        "#fcc0d8", "#fcc1da", "#fcc2dc", "#fcc3df", "#fcc3e1", "#fcc4e3", "#fcc5e5", "#fbc6e8",
        "#fbc6ea", "#fbc7ec", "#fbc8ef", "#fbc9f1", "#fbcaf3", "#fbcaf6", "#facbf8", "#faccfa",
    ),
    "magma": (
        "#000004", "#010005", "#010106", "#010108", "#020109", "#02020b", "#02020d", "#03030f",
        "#030312", "#040414", "#050416", "#060518", "#06051a", "#07061c", "#08071e", "#090720",
        "#0a0822", "#0b0924", "#0c0926", "#0d0a29", "#0e0b2b", "#100b2d", "#110c2f", "#120d31",
        "#130d34", "#140e36", "#150e38", "#160f3b", "#180f3d", "#19103f", "#1a1042", "#1c1044",
        "#1d1147", "#1e1149", "#20114b", "#21114e", "#221150", "#241253", "#251255", "#271258",
        "#29115a", "#2a115c", "#2c115f", "#2d1161", "#2f1163", "#311165", "#331067", "#341069",
        "#36106b", "#38106c", "#390f6e", "#3b0f70", "#3d0f71", "#3f0f72", "#400f74", "#420f75",
        "#440f76", "#451077", "#471078", "#491078", "#4a1079", "#4c117a", "#4e117b", "#4f127b",
        "#51127c", "#52137c", "#54137d", "#56147d", "#57157e", "#59157e", "#5a167e", "#5c167f",
        "#5d177f", "#5f187f", "#601880", "#621980", "#641a80", "#651a80", "#671b80", "#681c81",
        "#6a1c81", "#6b1d81", "#6d1d81", "#6e1e81", "#701f81", "#721f81", "#732081", "#752181",
        "#762181", "#782281", "#792282", "#7b2382", "#7c2382", "#7e2482", "#802582", "#812581",
        "#832681", "#842681", "#862781", "#882781", "#892881", "#8b2981", "#8c2981", "#8e2a81",
        "#902a81", "#912b81", "#932b80", "#942c80", "#962c80", "#982d80", "#992d80", "#9b2e7f",
        "#9c2e7f", "#9e2f7f", "#a02f7f", "#a1307e", "#a3307e", "#a5317e", "#a6317d", "#a8327d",
        "#aa337d", "#ab337c", "#ad347c", "#ae347b", "#b0357b", "#b2357b", "#b3367a", "#b5367a",
        "#b73779", "#b83779", "#ba3878", "#bc3978", "#bd3977", "#bf3a77", "#c03a76", "#c23b75",
        "#c43c75", "#c53c74", "#c73d73", "#c83e73", "#ca3e72", "#cc3f71", "#cd4071", "#cf4070",
        "#d0416f", "#d2426f", "#d3436e", "#d5446d", "#d6456c", "#d8456c", "#d9466b", "#db476a",
        "#dc4869", "#de4968", "#df4a68", "#e04c67", "#e24d66", "#e34e65", "#e44f64", "#e55064",
        "#e75263", "#e85362", "#e95462", "#ea5661", "#eb5760", "#ec5860", "#ed5a5f", "#ee5b5e",
        "#ef5d5e", "#f05f5e", "#f1605d", "#f2625d", "#f2645c", "#f3655c", "#f4675c", "#f4695c",
        "#f56b5c", "#f66c5c", "#f66e5c", "#f7705c", "#f7725c", "#f8745c", "#f8765c", "#f9785d",
        "#f9795d", "#f97b5d", "#fa7d5e", "#fa7f5e", "#fa815f", "#fb835f", "#fb8560", "#fb8761",
        "#fc8961", "#fc8a62", "#fc8c63", "#fc8e64", "#fc9065", "#fd9266", "#fd9467", "#fd9668",
        "#fd9869", "#fd9a6a", "#fd9b6b", "#fe9d6c", "#fe9f6d", "#fea16e", "#fea36f", "#fea571",
        "#fea772", "#fea973", "#feaa74", "#feac76", "#feae77", "#feb078", "#feb27a", "#feb47b",
        "#feb67c", "#feb77e", "#feb97f", "#febb81", "#febd82", "#febf84", "#fec185", "#fec287",
        "#fec488", "#fec68a", "#fec88c", "#feca8d", "#fecc8f", "#fecd90", "#fecf92", "#fed194",
        "#fed395", "#fed597", "#fed799", "#fed89a", "#fdda9c", "#fddc9e", "#fddea0", "#fde0a1",
        "#fde2a3", "#fde3a5", "#fde5a7", "#fde7a9", "#fde9aa", "#fdebac", "#fcecae", "#fceeb0",
        "#fcf0b2", "#fcf2b4", "#fcf4b6", "#fcf6b8", "#fcf7b9", "#fcf9bb", "#fcfbbd", "#fcfdbf",
    ),
    "vik": (
        "#001261", "#011462", "#011563", "#011764", "#011865", "#011a66", "#021c67", "#021d68",
        "#021f69", "#02206a", "#02226b", "#02236c", "#02256d", "#02276e", "#02286f", "#022a70",
        "#022b71", "#022d72", "#022e73", "#023074", "#023175", "#023376", "#023477", "#023678",
        "#023779", "#02397a", "#023a7b", "#033c7c", "#033e7d", "#033f7e", "#03417f", "#034280",
        "#034481", "#034582", "#034783", "#034984", "#034a85", "#044c86", "#044d87", "#044f88",
        "#055189", "#05528a", "#06548b", "#06568c", "#07578d", "#08598f", "#095b90", "#0b5d91",
        "#0c5e92", "#0e6093", "#106294", "#116496", "#136697", "#156798", "#176999", "#196b9a",
        "#1c6d9c", "#1e6f9d", "#20719e", "#2373a0", "#2575a1", "#2877a2", "#2b79a4", "#2d7ba5",
        "#307da6", "#337fa8", "#3681a9", "#3983ab", "#3c85ac", "#3f87ad", "#4289af", "#458bb0",
        "#488db2", "#4b90b3", "#4e92b4", "#5194b6", "#5496b7", "#5798b9", "#5a9aba", "#5d9cbb",
        "#619ebd", "#64a0be", "#67a2c0", "#6aa4c1", "#6da6c2", "#71a8c4", "#74aac5", "#77acc6",
        "#7aaec8", "#7db0c9", "#80b2ca", "#84b4cc", "#87b6cd", "#8ab8ce", "#8dbad0", "#90bcd1",
        "#94bed2", "#97c0d4", "#9ac2d5", "#9dc4d6", "#a0c5d8", "#a3c7d9", "#a7c9da", "#aacbdc",
        "#adcddd", "#b0cfde", "#b3d1df", "#b6d3e1", "#bad5e2", "#bdd6e3", "#c0d8e4", "#c3dae5",
        "#c6dbe6", "#c9dde7", "#ccdfe8", "#cfe0e8", "#d2e1e9", "#d5e3e9", "#d8e4e9", "#dbe5e9",
        "#dee6e9", "#e0e6e9", "#e2e7e8", "#e5e7e8", "#e7e7e7", "#e8e7e5", "#eae6e4", "#ebe6e2",
        "#ece5e0", "#ede4de", "#eee3dc", "#eee1da", "#eee0d8", "#eeded5", "#eeddd3", "#eedbd0",
        "#eed9cd", "#edd7cb", "#edd5c8", "#ecd3c5", "#ecd1c3", "#ebd0c0", "#eacebd", "#e9ccba",
        "#e9cab8", "#e8c8b5", "#e7c6b2", "#e6c4b0", "#e5c1ad", "#e4bfaa", "#e4bea8", "#e3bca5",
        "#e2baa2", "#e1b8a0", "#e0b69d", "#dfb49a", "#dfb298", "#deb095", "#ddae93", "#dcac90",
        "#dbaa8d", "#dba88b", "#daa688", "#d9a486", "#d8a283", "#d7a081", "#d69f7e", "#d69d7c",
        "#d59b79", "#d49977", "#d39774", "#d39572", "#d29470", "#d1926d", "#d0906b", "#cf8e68",
        "#cf8c66", "#ce8b64", "#cd8961", "#cc875f", "#cc855d", "#cb835a", "#ca8258", "#c98056",
        "#c97e53", "#c87c51", "#c77b4f", "#c6794c", "#c6774a", "#c57548", "#c47445", "#c37243",
        "#c27041", "#c26e3f", "#c16d3c", "#c06b3a", "#bf6938", "#be6736", "#be6533", "#bd6431",
        "#bc622f", "#bb602d", "#ba5e2a", "#b85c28", "#b75a26", "#b65824", "#b55521", "#b3531f",
        "#b2511d", "#b04f1b", "#af4c18", "#ad4a16", "#ab4814", "#a94512", "#a74310", "#a5400f",
        "#a33e0d", "#a13c0b", "#9f390a", "#9c3709", "#9a3508", "#983307", "#963107", "#942f06",
        "#912d06", "#8f2b06", "#8d2906", "#8b2706", "#892606", "#872406", "#852206", "#832106",
        "#811f06", "#7f1e06", "#7e1d06", "#7c1b06", "#7a1a06", "#781806", "#761706", "#741506",
        "#731406", "#711307", "#6f1107", "#6d1007", "#6c0e07", "#6a0d07", "#680c07", "#670a07",
        "#650907", "#630707", "#620607", "#600408", "#5e0308", "#5d0208", "#5b0108", "#590008",
    ),
    "roma": (
        "#7e1700", "#7f1a01", "#801d02", "#812003", "#822204", "#832504", "#842705", "#852a06",
        "#862c06", "#872e07", "#883008", "#8a3208", "#8b3409", "#8c360a", "#8d380b", "#8e3a0b",
        "#8f3c0c", "#903e0d", "#90400e", "#91420f", "#92440f", "#934610", "#944711", "#954912",
        "#964b12", "#974d13", "#984e14", "#995014", "#995215", "#9a5316", "#9b5517", "#9c5717",
        "#9d5818", "#9e5a19", "#9e5c19", "#9f5d1a", "#a05f1b", "#a1611c", "#a2621c", "#a2641d",
        "#a3651e", "#a4671e", "#a5681f", "#a66a20", "#a66c20", "#a76d21", "#a86f22", "#a97023",
        "#a97223", "#aa7324", "#ab7525", "#ac7726", "#ad7826", "#ad7a27", "#ae7c28", "#af7d29",
        "#b07f2a", "#b0802b", "#b1822c", "#b2842d", "#b3862e", "#b4872f", "#b58930", "#b58b31",
        "#b68c32", "#b78e33", "#b89034", "#b99235", "#ba9437", "#ba9538", "#bb9739", "#bc993b",
        "#bd9b3c", "#be9d3e", "#bf9f40", "#c0a141", "#c1a343", "#c1a545", "#c2a647", "#c3a848",
        "#c4aa4a", "#c5ac4c", "#c6ae4f", "#c7b051", "#c7b253", "#c8b455", "#c9b658", "#cab85a",
        "#cbba5d", "#cbbc5f", "#ccbe62", "#cdc064", "#cec267", "#cec46a", "#cfc66d", "#cfc86f",
        "#d0ca72", "#d0cc75", "#d1cd78", "#d1cf7b", "#d2d17e", "#d2d381", "#d2d484", "#d2d687",
        "#d2d78a", "#d2d98d", "#d2da90", "#d2dc93", "#d2dd96", "#d2de98", "#d1df9b", "#d1e19e",
        "#d1e2a1", "#d0e3a3", "#d0e4a6", "#cfe5a8", "#cee5ab", "#cde6ad", "#cce7b0", "#cce7b2",
        "#cbe8b4", "#c9e9b6", "#c8e9b8", "#c7e9ba", "#c6eabc", "#c4eabe", "#c3eac0", "#c1eac2",
        "#c0eac3", "#beeac5", "#bdeac6", "#bbeac8", "#b9eac9", "#b7eaca", "#b5eacc", "#b3e9cd",
        "#b1e9ce", "#afe8cf", "#ade8d0", "#abe7d1", "#a9e7d2", "#a6e6d2", "#a4e5d3", "#a2e5d4",
        "#9fe4d4", "#9de3d5", "#9be2d5", "#98e1d6", "#95e0d6", "#93dfd6", "#90ded7", "#8eddd7",
        "#8bdcd7", "#89dad7", "#86d9d7", "#83d8d7", "#81d7d7", "#7ed5d7", "#7bd4d7", "#79d2d7",
        "#76d1d7", "#74cfd6", "#71ced6", "#6eccd6", "#6ccbd6", "#69c9d5", "#67c7d5", "#64c6d5",
        "#62c4d4", "#60c2d4", "#5dc1d3", "#5bbfd3", "#59bdd2", "#57bcd2", "#55bad1", "#53b8d1",
        "#51b7d0", "#4fb5d0", "#4db3cf", "#4bb2ce", "#49b0ce", "#47aecd", "#46accc", "#44abcc",
        "#43a9cb", "#41a7cb", "#40a6ca", "#3ea4c9", "#3da2c9", "#3ca1c8", "#3a9fc7", "#399dc7",
        "#389cc6", "#379ac5", "#3698c5", "#3597c4", "#3495c3", "#3394c3", "#3292c2", "#3190c1",
        "#308fc1", "#308dc0", "#2f8cbf", "#2e8abf", "#2d88be", "#2d87bd", "#2c85bd", "#2b84bc",
        "#2b82bb", "#2a81bb", "#297fba", "#297eb9", "#287cb9", "#287ab8", "#2779b7", "#2677b7",
        "#2676b6", "#2574b5", "#2573b5", "#2471b4", "#246fb3", "#236eb3", "#236cb2", "#226ab1",
        "#2269b0", "#2167b0", "#2166af", "#2064ae", "#2062ae", "#1f60ad", "#1e5fac", "#1e5dab",
        "#1d5bab", "#1d5aaa", "#1c58a9", "#1b56a8", "#1b54a8", "#1a53a7", "#1951a6", "#194fa5",
        "#184da4", "#174ca4", "#164aa3", "#1548a2", "#1446a1", "#1344a0", "#1242a0", "#11409f",
        "#0f3f9e", "#0e3d9d", "#0c3b9c", "#0b399c", "#09379b", "#07359a", "#053399", "#033198",
    ),
    "RdBu_r": (
        "#053061", "#063264", "#073467", "#08366a", "#09386d", "#0a3b70", "#0c3d73", "#0d3f76",
        "#0e4179", "#0f437b", "#10457e", "#114781", "#124984", "#134c87", "#144e8a", "#15508d",
        "#175290", "#185493", "#195696", "#1a5899", "#1b5a9c", "#1c5c9f", "#1d5fa2", "#1e61a5",
        "#1f63a8", "#2065ab", "#2267ac", "#2369ad", "#246aae", "#266caf", "#276eb0", "#2870b1",
        "#2a71b2", "#2b73b3", "#2c75b4", "#2e77b5", "#2f79b5", "#307ab6", "#327cb7", "#337eb8",
        "#3480b9", "#3681ba", "#3783bb", "#3885bc", "#3a87bd", "#3b88be", "#3c8abe", "#3e8cbf",
        "#3f8ec0", "#408fc1", "#4291c2", "#4393c3", "#4695c4", "#4997c5", "#4c99c6", "#4f9bc7",
        "#529dc8", "#569fc9", "#59a1ca", "#5ca3cb", "#5fa5cd", "#62a7ce", "#65a9cf", "#68abd0",
        "#6bacd1", "#6eaed2", "#71b0d3", "#75b2d4", "#78b4d5", "#7bb6d6", "#7eb8d7", "#81bad8",
        "#84bcd9", "#87beda", "#8ac0db", "#8dc2dc", "#90c4dd", "#93c6de", "#96c7df", "#98c8e0",
        "#9bc9e0", "#9dcbe1", "#a0cce2", "#a2cde3", "#a5cee3", "#a7d0e4", "#a9d1e5", "#acd2e5",
        "#aed3e6", "#b1d5e7", "#b3d6e8", "#b6d7e8", "#b8d8e9", "#bbdaea", "#bddbea", "#c0dceb",
        "#c2ddec", "#c5dfec", "#c7e0ed", "#cae1ee", "#cce2ef", "#cfe4ef", "#d1e5f0", "#d2e6f0",
        "#d4e6f1", "#d5e7f1", "#d7e8f1", "#d8e9f1", "#dae9f2", "#dbeaf2", "#ddebf2", "#deebf2",
        "#e0ecf3", "#e1edf3", "#e3edf3", "#e4eef4", "#e6eff4", "#e7f0f4", "#e9f0f4", "#eaf1f5",
        "#ecf2f5", "#edf2f5", "#eff3f5", "#f0f4f6", "#f2f5f6", "#f3f5f6", "#f5f6f7", "#f6f7f7",
        "#f7f6f6", "#f7f5f4", "#f8f4f2", "#f8f3f0", "#f8f2ef", "#f8f1ed", "#f9f0eb", "#f9efe9",
        "#f9eee7", "#f9ede5", "#f9ebe3", "#faeae1", "#fae9df", "#fae8de", "#fae7dc", "#fbe6da",
        "#fbe5d8", "#fbe4d6", "#fbe3d4", "#fce2d2", "#fce0d0", "#fcdfcf", "#fcdecd", "#fdddcb",
        "#fddcc9", "#fddbc7", "#fdd9c4", "#fcd7c2", "#fcd5bf", "#fcd3bc", "#fbd0b9", "#fbceb7",
        "#fbccb4", "#facab1", "#fac8af", "#f9c6ac", "#f9c4a9", "#f9c2a7", "#f8bfa4", "#f8bda1",
        "#f8bb9e", "#f7b99c", "#f7b799", "#f7b596", "#f6b394", "#f6b191", "#f6af8e", "#f5ac8b",
        "#f5aa89", "#f5a886", "#f4a683", "#f3a481", "#f2a17f", "#f19e7d", "#f09c7b", "#ef9979",
        "#ee9677", "#ec9374", "#eb9172", "#ea8e70", "#e98b6e", "#e8896c", "#e6866a", "#e58368",
        "#e48066", "#e37e64", "#e27b62", "#e17860", "#df765e", "#de735c", "#dd7059", "#dc6e57",
        "#db6b55", "#da6853", "#d86551", "#d7634f", "#d6604d", "#d55d4c", "#d35a4a", "#d25849",
        "#d05548", "#cf5246", "#ce4f45", "#cc4c44", "#cb4942", "#c94741", "#c84440", "#c6413e",
        "#c53e3d", "#c43b3c", "#c2383a", "#c13639", "#bf3338", "#be3036", "#bd2d35", "#bb2a34",
        "#ba2832", "#b82531", "#b72230", "#b61f2e", "#b41c2d", "#b3192c", "#b1182b", "#ae172a",
        "#ab162a", "#a81529", "#a51429", "#a21328", "#9f1228", "#9c1127", "#991027", "#960f27",
        "#930e26", "#900d26", "#8d0c25", "#8a0b25", "#870a24", "#840924", "#810823", "#7f0823",
        "#7c0722", "#790622", "#760521", "#730421", "#700320", "#6d0220", "#6a011f", "#67001f",
    ),
    "coolwarm": (
        "#3b4cc0", "#3c4ec2", "#3d50c3", "#3e51c5", "#3f53c6", "#4055c8", "#4257c9", "#4358cb",
        "#445acc", "#455cce", "#465ecf", "#485fd1", "#4961d2", "#4a63d3", "#4b64d5", "#4c66d6",
        "#4e68d8", "#4f69d9", "#506bda", "#516ddb", "#536edd", "#5470de", "#5572df", "#5673e0",
        "#5875e1", "#5977e3", "#5a78e4", "#5b7ae5", "#5d7ce6", "#5e7de7", "#5f7fe8", "#6180e9",
        "#6282ea", "#6384eb", "#6485ec", "#6687ed", "#6788ee", "#688aef", "#6a8bef", "#6b8df0",
        "#6c8ff1", "#6e90f2", "#6f92f3", "#7093f3", "#7295f4", "#7396f5", "#7597f6", "#7699f6",
        "#779af7", "#799cf8", "#7a9df8", "#7b9ff9", "#7da0f9", "#7ea1fa", "#80a3fa", "#81a4fb",
        "#82a6fb", "#84a7fc", "#85a8fc", "#86a9fc", "#88abfd", "#89acfd", "#8badfd", "#8caffe",
        "#8db0fe", "#8fb1fe", "#90b2fe", "#92b4fe", "#93b5fe", "#94b6ff", "#96b7ff", "#97b8ff",
        "#98b9ff", "#9abbff", "#9bbcff", "#9dbdff", "#9ebeff", "#9fbfff", "#a1c0ff", "#a2c1ff",
        "#a3c2fe", "#a5c3fe", "#a6c4fe", "#a7c5fe", "#a9c6fd", "#aac7fd", "#abc8fd", "#adc9fd",
        "#aec9fc", "#afcafc", "#b1cbfc", "#b2ccfb", "#b3cdfb", "#b5cdfa", "#b6cefa", "#b7cff9",
        "#b9d0f9", "#bad0f8", "#bbd1f8", "#bcd2f7", "#bed2f6", "#bfd3f6", "#c0d4f5", "#c1d4f4",
        "#c3d5f4", "#c4d5f3", "#c5d6f2", "#c6d6f1", "#c7d7f0", "#c9d7f0", "#cad8ef", "#cbd8ee",
        "#ccd9ed", "#cdd9ec", "#cedaeb", "#cfdaea", "#d1dae9", "#d2dbe8", "#d3dbe7", "#d4dbe6",
        "#d5dbe5", "#d6dce4", "#d7dce3", "#d8dce2", "#d9dce1", "#dadce0", "#dbdcde", "#dcdddd",
        "#dddcdc", "#dedcdb", "#dfdbd9", "#e0dbd8", "#e1dad6", "#e2dad5", "#e3d9d3", "#e4d9d2",
        "#e5d8d1", "#e6d7cf", "#e7d7ce", "#e8d6cc", "#e9d5cb", "#ead5c9", "#ead4c8", "#ebd3c6",
        "#ecd3c5", "#edd2c3", "#edd1c2", "#eed0c0", "#efcfbf", "#efcebd", "#f0cdbb", "#f1cdba",
        "#f1ccb8", "#f2cbb7", "#f2cab5", "#f2c9b4", "#f3c8b2", "#f3c7b1", "#f4c6af", "#f4c5ad",
        "#f5c4ac", "#f5c2aa", "#f5c1a9", "#f5c0a7", "#f6bfa6", "#f6bea4", "#f6bda2", "#f7bca1",
        "#f7ba9f", "#f7b99e", "#f7b89c", "#f7b79b", "#f7b599", "#f7b497", "#f7b396", "#f7b194",
        "#f7b093", "#f7af91", "#f7ad90", "#f7ac8e", "#f7aa8c", "#f7a98b", "#f7a889", "#f7a688",
        "#f6a586", "#f6a385", "#f6a283", "#f5a081", "#f59f80", "#f59d7e", "#f59c7d", "#f49a7b",
        "#f4987a", "#f39778", "#f39577", "#f39475", "#f29274", "#f29072", "#f18f71", "#f18d6f",
        "#f08b6e", "#f08a6c", "#ef886b", "#ee8669", "#ee8468", "#ed8366", "#ec8165", "#ec7f63",
        "#eb7d62", "#ea7b60", "#e97a5f", "#e9785d", "#e8765c", "#e7745b", "#e67259", "#e57058",
        "#e46e56", "#e36c55", "#e36b54", "#e26952", "#e16751", "#e0654f", "#df634e", "#de614d",
        "#dd5f4b", "#dc5d4a", "#da5a49", "#d95847", "#d85646", "#d75445", "#d65244", "#d55042",
        "#d44e41", "#d24b40", "#d1493f", "#d0473d", "#cf453c", "#cd423b", "#cc403a", "#cb3e38",
        "#ca3b37", "#c83836", "#c73635", "#c53334", "#c43032", "#c32e31", "#c12b30", "#c0282f",
        "#be242e", "#bd1f2d", "#bb1b2c", "#ba162b", "#b8122a", "#b70d28", "#b50927", "#b40426",
    ),
}

_CANONICAL_LOWER = {k.lower().replace("_", "").replace("-", ""): v for k, v in PALETTE_ALIASES.items()}
_CANONICAL_LOWER.update({
    "viridis": "viridis",
    "cividis": "cividis",
    "batlow": "batlow",
    "magma": "magma",
    "vik": "vik",
    "roma": "roma",
    "rdbur": "RdBu_r",
    "coolwarm": "coolwarm",
    "okabeito": "OkabeIto",
})


def resolve_palette_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("unsupported_scientific_palette")
    if name in PALETTE_ALIASES:
        return PALETTE_ALIASES[name]
    normalized = name.strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    if normalized in _CANONICAL_LOWER:
        return _CANONICAL_LOWER[normalized]
    raise ValueError("unsupported_scientific_palette")


def is_diverging(name: str) -> bool:
    return resolve_palette_name(name) in DIVERGING_PALETTES


def lut(name: str) -> tuple[str, ...]:
    canonical = resolve_palette_name(name)
    if canonical not in LUT:
        raise ValueError("unsupported_scientific_palette")
    return LUT[canonical]


def sample(name: str, t: float) -> str:
    if isinstance(t, bool) or not isinstance(t, numbers.Real) or not math.isfinite(t):
        raise ValueError("palette_coordinate_must_be_finite")
    value = float(t)
    if value < 0.0 or value > 1.0:
        raise ValueError("palette_coordinate_out_of_range")
    index = int(math.floor(min(1.0, max(0.0, value)) * 255 + 0.5))
    return lut(name)[index]


def palette_hex(name: str, index: int) -> str:
    if type(index) is not int or not 0 <= index < 256:
        raise ValueError("palette_index_out_of_range")
    return lut(name)[index]


def plotly_colorscale(name: str) -> list[list[float | str]]:
    table = lut(name)
    return [[i / 255.0, color] for i, color in enumerate(table)]


def register_matplotlib_colormaps() -> None:
    try:
        from matplotlib import colormaps
        from matplotlib.colors import ListedColormap
    except ImportError:
        return
    for name in ("batlow", "vik", "roma"):
        if name not in colormaps:
            cmap = ListedColormap(list(LUT[name]), name=name)
            colormaps.register(cmap, name=name)
        rev_name = f"{name}_r"
        if rev_name not in colormaps:
            cmap_r = ListedColormap(list(reversed(LUT[name])), name=rev_name)
            colormaps.register(cmap_r, name=rev_name)


def matplotlib_colormap(name: str):
    canonical = resolve_palette_name(name)
    if canonical not in LUT:
        raise ValueError("unsupported_scientific_palette")
    register_matplotlib_colormaps()
    from matplotlib import colormaps
    return colormaps[canonical]


def category(index):
    return OKABE_ITO[index % len(OKABE_ITO)], SHAPES[(index // len(OKABE_ITO)) % len(SHAPES)]


def plotly_category(index: int) -> tuple[str, str]:
    return OKABE_ITO[index % len(OKABE_ITO)], PLOTLY_SHAPES[(index // len(OKABE_ITO)) % len(PLOTLY_SHAPES)]


def collapse_categories(
    values,
    *,
    max_categories: int = 8,
    other_label: str = OTHER_LABEL,
    priority_order=None,
) -> dict:
    if type(max_categories) is not int or max_categories < 2:
        raise ValueError("max_categories must be an integer >= 2")
    raw = list(values)
    present = [v for v in raw if v is not None]
    counts = Counter(present)
    if priority_order is not None:
        order_index = {label: idx for idx, label in enumerate(priority_order)}
        unique = sorted(counts.keys(), key=lambda label: (order_index.get(label, len(order_index)), -counts[label], str(label)))
    else:
        unique = sorted(counts.keys(), key=lambda label: (-counts[label], str(label)))

    if len(unique) <= max_categories:
        color_map = {label: OKABE_ITO[i % len(OKABE_ITO)] for i, label in enumerate(unique)}
        return {
            "mapped_values": list(raw),
            "color_map": color_map,
            "kept_labels": list(unique),
            "collapsed_labels": [],
            "collapsed_count": 0,
        }

    keep_n = max_categories - 1
    non_other = [u for u in unique if u != other_label]
    kept = non_other[:keep_n]
    kept_set = set(kept)
    collapsed = [u for u in unique if u not in kept_set]
    collapsed_set = set(collapsed)
    # Keep top-7 within OKABE_ITO[:7], avoiding #000000 reserved at index 7.
    base_colors = OKABE_ITO[:7]
    color_map = {label: base_colors[i % len(base_colors)] for i, label in enumerate(kept)}
    color_map[other_label] = OTHER_COLOR
    mapped = [None if v is None else (other_label if v in collapsed_set else v) for v in raw]
    return {
        "mapped_values": mapped,
        "color_map": color_map,
        "kept_labels": kept,
        "collapsed_labels": collapsed,
        "collapsed_count": len(collapsed),
    }


categorical_top_n = collapse_categories


def continuous_domain(palette, low, high):
    canonical = resolve_palette_name(palette)
    if canonical not in PALETTES:
        raise ValueError("unsupported_scientific_palette")
    if any(isinstance(v, bool) or not isinstance(v, numbers.Real) or not math.isfinite(v) for v in (low, high)):
        raise ValueError("continuous_domain_requires_finite_bounds")
    lo, hi = float(low), float(high)
    if lo > hi:
        raise ValueError("continuous_domain_requires_ordered_bounds")
    if is_diverging(canonical):
        bound = max(abs(lo), abs(hi))
        return -bound, bound
    return lo, hi


def diverging_bounds(values, *, symmetric_cap=None) -> dict:
    finite_vals = []
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, numbers.Real) or not math.isfinite(v):
            raise ValueError("plot_requires_finite_number")
        finite_vals.append(float(v))
    bound = max((abs(v) for v in finite_vals), default=1.0)
    if bound == 0.0:
        bound = 1.0
    n_clipped = 0
    clipping_disclosure = None
    if symmetric_cap is not None:
        if isinstance(symmetric_cap, bool) or not isinstance(symmetric_cap, numbers.Real) or not math.isfinite(symmetric_cap) or symmetric_cap <= 0:
            raise ValueError("symmetric_cap_must_be_positive_finite")
        cap = float(symmetric_cap)
        if bound > cap:
            n_clipped = sum(abs(v) > cap for v in finite_vals)
            bound = cap
            clipping_disclosure = f"{n_clipped} value(s) clipped symmetrically to [-{bound:g}, +{bound:g}]."
    return {
        "domain": [-bound, bound],
        "zmid": 0,
        "zmin": -bound,
        "zmax": bound,
        "n_clipped": n_clipped,
        "clipping_disclosure": clipping_disclosure,
    }


register_matplotlib_colormaps()
