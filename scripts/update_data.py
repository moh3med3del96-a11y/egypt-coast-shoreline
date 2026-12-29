#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
تحديث بيانات خط شاطئ الساحل المصري (السلوم–رفح) من Sentinel-2 L2A.

المصدر الوحيد للصور: Planetary Computer STAC (عام، دون حساب) —
collection ``sentinel-2-l2a``. لا Landsat ولا Sentinel-1 SAR.

المنهجية باختصار (التفاصيل والـ schema في README.md):
  * NDWI = (B03 - B08) / (B03 + B08) بعتبة مشتركة ثابتة لكل القطاعات والشهور.
  * حجب SCL (سحب/ظل/سيرس/ثلج/مشبّع/لا بيانات) مع توسيع قناع السحب.
  * شريط ساحلي حول خط مرجعي لكل قطاع؛ لا تحليل عميقًا داخل اليابسة أو البحر.
  * مركّب شهري per-pixel median للشهر الحالي أسبوعيًا + أرشيف آخر 12 شهرًا
    يُستكمل تدريجيًا بحد آمن لكل تشغيل.
  * أحدث مشهد صالح لكل قطاع فقط عند ظهور مشهد جديد صالح، مع cascade:
    latest valid -> adjacent scene -> short composite 7/14/30 يومًا ->
    ملء أجزاء بلا بكسل صالح من مركّب الشهر الحالي (مصدر monthly_composite،
    خارج الإحصاء) -> فجوة موثقة.
  * تنظيف: الإبقاء على مكوّن البحر المفتوح الرئيسي فقط (حذف مكوّنات
    البحيرات الداخلية والجزر/الضفاف البحرية المنفصلة).
  * بوابة جودة + عدم يقين + provenance لكل قطاع/شهر.
  * triage رخيص من بيانات STAC الوصفية قبل أي تحميل، وذاكرة بالمشاهد
    المفحوصة/المرفوضة في data/state.json، وcheckpoint لكل قطاع في
    .checkpoints/ (لا يُرفع إلى Git) للاستئناف بعد انقطاع.

الإخراج JSON مضغوط بإحداثيات delta-encoded مضروبة في 1e5 (انظر README).
لا تُحفظ أي صور خام في المستودع.

التشغيل:
  python scripts/update_data.py --dry-run --sector burullus-damietta
  python scripts/update_data.py --mode weekly
  python scripts/update_data.py --mode current-month --sector rashid-burullus
  python scripts/update_data.py --mode month --month 2026-01 --sector burullus-damietta
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import math
import os
import sys
import time
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

# إعدادات GDAL لقراءة COG عبر HTTP بكفاءة (قبل استيراد rasterio)
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "3")
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None  # type: ignore

# مكتبات جغرافية: مطلوبة للاستخراج الفعلي، غير مطلوبة لـ --dry-run
# ولا لاختبارات الدوال النقية (ترميز/تخطيط شهور).
try:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import rasterize as rio_rasterize
    from rasterio.features import shapes as rio_shapes
    from rasterio.transform import Affine
    from rasterio.warp import reproject as rio_reproject
    from shapely.geometry import LineString, MultiLineString, Point, Polygon, shape
    from shapely.ops import linemerge, transform as shapely_transform
    from shapely.strtree import STRtree
    import shapely
    from pyproj import Transformer

    HAS_GEO = True
except ImportError:  # pragma: no cover
    HAS_GEO = False

# ---------------------------------------------------------------------------
# ثوابت المنهجية (موثقة في README — تغييرها يغيّر قابلية المقارنة عبر الزمن)
# ---------------------------------------------------------------------------
STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
SAS_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/sentinel-2-l2a"
COLLECTION = "sentinel-2-l2a"

NDWI_THRESHOLD = 0.0          # عتبة مشتركة ثابتة: NDWI >= 0 يعني ماء
THRESHOLD_SENSITIVITY = 0.05  # إعادة استخراج عند ±0.05 لتقدير الحساسية
RESOLUTION_M = 10             # دقة شبكة التحليل (متر)
STRIP_HALF_WIDTH_M = 2000     # نصف عرض الشريط الساحلي حول الخط المرجعي
STRIP_INNER_MARGIN_M = 150    # استبعاد حواف الشريط من الخط المستخرج
MIN_SEGMENT_M = 300           # أقصر مقطع خط يُحتفظ به
SIMPLIFY_TOLERANCE_M = 8      # تبسيط الخط بعد الاستخراج
COORD_SCALE = 100000          # delta scaled 1e5

# SCL: 0 لا بيانات، 1 مشبّع/معيب، 2 منطقة داكنة، 3 ظل سحب، 4 نبات،
# 5 تربة/صخر عارٍ، 6 ماء، 7 غير مصنّف، 8 سحب متوسطة، 9 سحب عالية،
# 10 سيرس، 11 ثلج/جليد. الصالح للتحليل فقط: 4، 5، 6.
SCL_VALID = (4, 5, 6)
SCL_CLOUD = (3, 8, 9, 10)
CLOUD_DILATE_PX = 2           # توسيع قناع السحب (بكسلات بدقة الشبكة)

MAX_CLOUD_COVER_TRIAGE = 60.0     # رفض من البيانات الوصفية فوق هذا
MAX_SCENES_PER_SECTOR_MONTH = 16  # سقف مشاهد/بلاطات المركّب الشهري
LATEST_LOOKBACK_DAYS = 45         # عند غياب خط أحدث سابق
LATEST_MAX_DOWNLOAD_ATTEMPTS = 3  # محاولات تحميل لكل قطاع في التشغيل
ADJACENT_WINDOW_DAYS = 12         # نافذة المشهد المجاور حول المشهد الأساسي
SHORT_COMPOSITE_DAYS = (7, 14, 30)
KEEP_MONTHS = 12
GAP_COVER_DISTANCE_M = 600        # عينة مرجعية «مغطاة» إن وُجد خط ضمن هذه المسافة
REF_SAMPLE_STEP_M = 100
TRANSECT_STEP_M = 200
TRANSECT_HALF_LENGTH_M = 900

SCHEMA_VERSION = 1
NODATA_I16 = -32768

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT / "data"
DEFAULT_CHECKPOINT_DIR = ROOT / ".checkpoints"


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}Z] {msg}", flush=True)


# ---------------------------------------------------------------------------
# القطاعات: خط مرجعي تقريبي على الساحل (غرب -> شرق، البحر شمالًا/يسارًا).
# الخط المرجعي لتحديد الشريط والعينات فقط، وليس خط شاطئ منشورًا.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Sector:
    """قطاع كما في data/index.json الحالي: anchor/mid/bbox/km.

    الخط المرجعي = anchor -> mid -> anchor القطاع التالي (أو نهاية
    الساحل للقطاع الأخير)، وهو تقريبي لتحديد الشريط والقياس فقط.
    """
    id: str
    name: str
    anchor: tuple[float, float]
    mid: tuple[float, float]
    bbox: tuple[float, float, float, float]
    km: float
    reference: tuple[tuple[float, float], ...]

    @property
    def center(self) -> tuple[float, float]:
        return self.mid

    @property
    def utm_epsg(self) -> int:
        return 32635 if self.mid[0] < 30.0 else 32636


# (id, الاسم, anchor, mid, bbox, km) — مطابقة لبيانات الواجهة الحالية
_SECTOR_ROWS = (
    ("sallum-barrani", "السلوم – سيدي براني", (25.16, 31.55), (25.691641, 31.5731334), (25.1595336, 31.5030164, 25.9365481, 31.6285003), 80.5),
    ("barrani-negila", "سيدي براني – النجيلة", (25.93, 31.60), (26.1790547, 31.567946), (25.9365481, 31.4887909, 26.6536528, 31.6209315), 87.7),
    ("negila-matrouh", "النجيلة – مرسى مطروح", (26.65, 31.48), (27.0241141, 31.4088706), (26.6536528, 31.3572307, 27.2386774, 31.4891569), 75.4),
    ("matrouh-rashekma", "مرسى مطروح – رأس الحكمة", (27.24, 31.35), (27.6081732, 31.1945605), (27.2386774, 31.1771835, 27.841756, 31.3729785), 84.5),
    ("rashekma-alamein", "رأس الحكمة – العلمين", (27.85, 31.22), (28.5962963, 31.0312676), (27.841756, 30.8563084, 28.9558419, 31.2470486), 153.2),
    ("alamein-borg", "العلمين – برج العرب", (28.95, 30.83), (29.0254766, 30.8313275), (28.9558419, 30.8196912, 29.5380521, 30.9682859), 65.4),
    ("borg-alex", "برج العرب – الإسكندرية", (29.55, 30.93), (29.8103116, 31.1342629), (29.5380521, 30.9682859, 29.9167782, 31.2146051), 71.1),
    ("alex-rashid", "الإسكندرية – رشيد", (29.92, 31.21), (30.0188523, 31.2885398), (29.9167782, 31.2126132, 30.4111299, 31.4827692), 89.3),
    ("rashid-burullus", "رشيد – البرلس", (30.42, 31.50), (30.967722, 31.5842997), (30.4111299, 31.4551072, 31.0938241, 31.6017423), 74.0),
    ("burullus-damietta", "البرلس – جمصة – دمياط", (31.08, 31.57), (31.4341003, 31.487382), (31.0938241, 31.4423394, 31.8331996, 31.6017423), 87.4),
    ("damietta-portsaid", "دمياط / رأس البر – بورسعيد", (31.82, 31.52), (32.0039034, 31.409198), (31.8331996, 31.2742872, 32.2968381, 31.5276178), 67.7),
    ("portsaid-bardawil", "بورسعيد – بحيرة البردويل", (32.30, 31.26), (32.4832901, 31.1468813), (32.2968381, 31.0558242, 33.0274868, 31.2797172), 91.0),
    ("bardawil-arish", "البردويل – العريش", (33.05, 31.17), (33.4189886, 31.1709459), (33.0274868, 31.1132, 33.802899, 31.2300229), 79.2),
    ("arish-rafah", "العريش – رفح", (33.80, 31.13), (33.867121, 31.1598135), (33.802899, 31.1449124, 34.2110676, 31.3175286), 49.3),
)
_COAST_END = (34.24, 31.30)  # نهاية تقريبية عند رفح

# خطوط مرجعية مفصلة لكل قطاع، مشتقة من خطوط Composite ديسمبر 2026
# المنشورة ومبسطة (~400م). الخط التقريبي anchor->mid->anchor كان يبعد
# كيلومترات عن الشاطئ الفعلي في قطاعات كثيرة، فخرج الشاطئ من شريط
# التحليل ±2000م وفشلت بوابة الجودة رغم صحة البكسلات (يناير 2026).
_REFERENCE_POINTS: dict[str, tuple[tuple[float, float], ...]] = {
    "sallum-barrani": ((25.15975, 31.5585), (25.17483, 31.53405), (25.21768, 31.51851), (25.29322, 31.50519), (25.39767, 31.50311), (25.52116, 31.52373), (25.87097, 31.62569), (25.90656, 31.62813), (25.93962, 31.61981)),
    "barrani-negila": ((25.93354, 31.62196), (26.08003, 31.59559), (26.33466, 31.52563), (26.44775, 31.51115), (26.49679, 31.49506), (26.55929, 31.50573), (26.57606, 31.49317), (26.58111, 31.49777), (26.5894, 31.49248), (26.58644, 31.49845), (26.58934, 31.49967), (26.60408, 31.48937), (26.65721, 31.48902)),
    "negila-matrouh": ((26.65275, 31.48988), (26.70823, 31.48148), (26.75166, 31.48342), (26.77795, 31.47208), (26.78651, 31.46032), (26.83819, 31.44179), (26.98269, 31.44213), (27.00219, 31.42759), (27.01134, 31.41145), (27.06435, 31.40632), (27.06565, 31.39213), (27.07852, 31.38207), (27.20527, 31.37313), (27.2094, 31.37218), (27.18247, 31.37127), (27.17796, 31.36044), (27.21613, 31.36157), (27.21709, 31.36191), (27.21718, 31.36201), (27.2173, 31.36221), (27.218, 31.36212), (27.21762, 31.36398), (27.22041, 31.36516), (27.23561, 31.35746), (27.18656, 31.36934), (27.19041, 31.36735), (27.1909, 31.3677), (27.19123, 31.36811), (27.19166, 31.3687), (27.19218, 31.36947), (27.19304, 31.37054), (27.19471, 31.37135), (27.2057, 31.36924), (27.20991, 31.3703), (27.21146, 31.37012), (27.21326, 31.37017), (27.21379, 31.37017), (27.21419, 31.37013), (27.22396, 31.36504), (27.22626, 31.36916), (27.21077, 31.37179), (27.23803, 31.35712), (27.24151, 31.3587)),
    "matrouh-rashekma": ((27.238, 31.35712), (27.254, 31.36165), (27.24101, 31.36723), (27.25775, 31.36652), (27.25467, 31.36094), (27.26541, 31.35748), (27.26589, 31.36726), (27.34007, 31.37296), (27.34659, 31.36699), (27.34731, 31.34031), (27.34781, 31.36654), (27.35229, 31.365), (27.35313, 31.32948), (27.36788, 31.31513), (27.38575, 31.26233), (27.40502, 31.24104), (27.45308, 31.21346), (27.55439, 31.20717), (27.56725, 31.19335), (27.63691, 31.19621), (27.63678, 31.18418), (27.68125, 31.18125), (27.68125, 31.18125), (27.65285, 31.17806), (27.67558, 31.17711), (27.76192, 31.19732), (27.84357, 31.22789)),
    "rashekma-alamein": ((27.83902, 31.22423), (27.85439, 31.23936), (27.85426, 31.24697), (27.86715, 31.24143), (27.86959, 31.19553), (27.8915, 31.1698), (27.88923, 31.13918), (27.89582, 31.11809), (27.92516, 31.09831), (28.04597, 31.08584), (28.15694, 31.09213), (28.20291, 31.07297), (28.27768, 31.07417), (28.3159, 31.06728), (28.40227, 31.08769), (28.43765, 31.08935), (28.44898, 31.08042), (28.45684, 31.08311), (28.46232, 31.08293), (28.45458, 31.07849), (28.47185, 31.07453), (28.4707, 31.06817), (28.48051, 31.06082), (28.506, 31.05974), (28.51563, 31.05117), (28.55714, 31.05263), (28.56769, 31.04224), (28.59313, 31.03809), (28.60045, 31.0198), (28.61545, 31.01308), (28.65887, 31.0037), (28.70919, 31.00245), (28.72846, 30.98569), (28.76265, 30.98407), (28.75964, 30.97571), (28.77198, 30.96888), (28.7678, 30.96799), (28.76523, 30.96371), (28.76995, 30.96804), (28.79625, 30.95598), (28.83064, 30.95281), (28.83755, 30.93349), (28.8332, 30.92878), (28.8422, 30.91717), (28.90118, 30.88843), (28.89346, 30.88569), (28.9035, 30.8829), (28.90567, 30.87406), (28.95684, 30.85597)),
    "alamein-borg": ((28.95296, 30.85741), (28.98414, 30.84926), (28.97734, 30.8439), (28.98893, 30.84201), (28.98767, 30.83769), (29.0244, 30.83457), (29.01944, 30.82834), (29.0254, 30.82574), (29.02225, 30.82743), (29.02548, 30.83101), (29.07687, 30.81705), (29.07391, 30.8202), (29.14293, 30.82239), (29.22257, 30.84013), (29.34331, 30.87828), (29.52765, 30.96304)),
    "borg-alex": ((29.60475, 31.01153), (29.75847, 31.11519), (29.79474, 31.1577), (29.79792, 31.15729), (29.79762, 31.14403), (29.79763, 31.14401), (29.79763, 31.14398), (29.79764, 31.14393), (29.79765, 31.14387), (29.79763, 31.14378), (29.79757, 31.14367), (29.79724, 31.14312), (29.79732, 31.14315), (29.7974, 31.14325), (29.7975, 31.1434), (29.79763, 31.1436), (29.79768, 31.14381), (29.79765, 31.14401), (29.79754, 31.14421), (29.7972, 31.14456), (29.79535, 31.1455), (29.79066, 31.14313), (29.78976, 31.14558), (29.79643, 31.14981), (29.79732, 31.15035), (29.79803, 31.15077), (29.79857, 31.15107), (29.79923, 31.15138), (29.79945, 31.15145), (29.79958, 31.15148), (29.79967, 31.15144), (29.80276, 31.15348), (29.80673, 31.15122), (29.80393, 31.16183), (29.80128, 31.15916), (29.79741, 31.14298), (29.79738, 31.14269), (29.79731, 31.14252), (29.79216, 31.13641), (29.79339, 31.13463), (29.80152, 31.14287), (29.80234, 31.13631), (29.80977, 31.13424), (29.80998, 31.13988), (29.81338, 31.13423), (29.84089, 31.14971), (29.84758, 31.1556), (29.83913, 31.18214), (29.84676, 31.16587), (29.8521, 31.18397), (29.84685, 31.18744), (29.87029, 31.20788), (29.87468, 31.20513), (29.87816, 31.21213), (29.88555, 31.21458), (29.88671, 31.21373), (29.88844, 31.21417), (29.88878, 31.21423), (29.88903, 31.21426), (29.89143, 31.21385), (29.89159, 31.21431), (29.88898, 31.21431), (29.88661, 31.21322), (29.88655, 31.21239), (29.88403, 31.21188), (29.8829, 31.20855), (29.89676, 31.20082), (29.90726, 31.20918), (29.90422, 31.2136), (29.91934, 31.2147)),
    "alex-rashid": ((29.91389, 31.21139), (29.95928, 31.24119), (29.97061, 31.25647), (29.97769, 31.25586), (29.97311, 31.25648), (29.98558, 31.26313), (29.98693, 31.27031), (30.00646, 31.2779), (30.0122, 31.28999), (30.03479, 31.29312), (30.04058, 31.30274), (30.03976, 31.30338), (30.03549, 31.30311), (30.03417, 31.30325), (30.03406, 31.30324), (30.03398, 31.30322), (30.03382, 31.30321), (30.03327, 31.30326), (30.03288, 31.30332), (30.03256, 31.30337), (30.03197, 31.30354), (30.03157, 31.30353), (30.03729, 31.30663), (30.01934, 31.29318), (30.019, 31.29216), (30.01932, 31.2922), (30.01957, 31.29258), (30.03884, 31.30672), (30.04553, 31.30564), (30.05218, 31.32097), (30.05647, 31.31988), (30.07836, 31.30802), (30.07281, 31.30979), (30.08728, 31.28257), (30.12619, 31.27125), (30.17724, 31.27353), (30.17718, 31.26904), (30.17873, 31.26922), (30.17786, 31.27139), (30.17799, 31.27396), (30.17831, 31.27463), (30.18145, 31.27034), (30.18287, 31.27128), (30.18082, 31.27272), (30.17981, 31.27424), (30.17983, 31.2749), (30.20685, 31.27905), (30.24682, 31.29709), (30.30075, 31.33572), (30.29774, 31.34048), (30.29748, 31.34169), (30.29768, 31.34292), (30.30399, 31.34144), (30.34348, 31.4028), (30.35825, 31.43766), (30.36261, 31.46685), (30.37496, 31.45763), (30.37079, 31.47567), (30.39242, 31.48263), (30.39369, 31.47688), (30.41245, 31.47142)),
    "rashid-burullus": ((30.40834, 31.47308), (30.43511, 31.46445), (30.43421, 31.46166), (30.43843, 31.458), (30.44356, 31.45507), (30.43509, 31.46132), (30.43696, 31.46547), (30.4449, 31.45671), (30.48655, 31.45355), (30.54261, 31.46035), (30.70229, 31.50159), (30.96804, 31.58515), (30.96551, 31.57931), (30.97785, 31.57737), (30.98039, 31.5786), (30.97319, 31.58059), (30.97085, 31.58421), (31.00915, 31.59375), (31.09718, 31.60224)),
    "burullus-damietta": ((31.0905, 31.602), (31.13264, 31.59854), (31.18601, 31.58309), (31.18318, 31.57808), (31.18609, 31.58203), (31.27376, 31.55935), (31.34657, 31.53228), (31.49596, 31.46092), (31.56414, 31.4462), (31.55744, 31.44276), (31.65689, 31.45668), (31.7226, 31.47349), (31.74357, 31.48573), (31.75379, 31.48366), (31.75146, 31.46231), (31.77, 31.45133), (31.77189, 31.45318), (31.7643, 31.46014), (31.76644, 31.46254), (31.75854, 31.47838), (31.76297, 31.48727), (31.75814, 31.47658), (31.75777, 31.47623), (31.75902, 31.4716), (31.76216, 31.46869), (31.76342, 31.46825), (31.76359, 31.46822), (31.76372, 31.46821), (31.7638, 31.46823), (31.76392, 31.46821), (31.76473, 31.4679), (31.76596, 31.46779), (31.76764, 31.46711), (31.76942, 31.4657), (31.77003, 31.46486), (31.771, 31.46416), (31.77122, 31.46381), (31.77156, 31.46347), (31.77181, 31.46325), (31.772, 31.46308), (31.77501, 31.46086), (31.7676, 31.46321), (31.77261, 31.45906), (31.76794, 31.48875), (31.79952, 31.49805), (31.83418, 31.52023)),
    "damietta-portsaid": ((31.83045, 31.51676), (31.84391, 31.52765), (31.8416, 31.52071), (31.84523, 31.52639), (31.86713, 31.5198), (31.91214, 31.51946), (31.95719, 31.49084), (31.95804, 31.48166), (31.95881, 31.47981), (31.95911, 31.47965), (31.95958, 31.47988), (31.95976, 31.47992), (31.95989, 31.47992), (31.95997, 31.47988), (31.96025, 31.479), (31.96075, 31.4794), (31.96067, 31.47947), (31.95905, 31.49731), (31.96165, 31.49504), (31.96372, 31.49371), (31.95895, 31.50295), (31.96706, 31.50005), (31.95974, 31.47945), (31.96001, 31.47858), (31.95937, 31.47924), (31.95978, 31.47821), (31.96117, 31.47812), (31.96142, 31.47984), (31.96746, 31.46397), (31.97396, 31.4552), (31.97532, 31.44989), (31.97567, 31.44932), (31.97596, 31.44912), (31.97627, 31.44901), (31.97641, 31.44894), (31.97665, 31.44872), (31.97742, 31.45313), (31.97777, 31.44855), (31.97898, 31.44583), (31.98, 31.4442), (31.98067, 31.44319), (31.98122, 31.44233), (31.98166, 31.44165), (31.98218, 31.44075), (31.98346, 31.43562), (31.98291, 31.43562), (31.98262, 31.4376), (31.98231, 31.43794), (31.98206, 31.43838), (31.98195, 31.43855), (31.9818, 31.43873), (31.98081, 31.43977), (31.98015, 31.44019), (31.97967, 31.44174), (31.97755, 31.44388), (31.97833, 31.44468), (31.9771, 31.44424), (31.97741, 31.44599), (31.97618, 31.44781), (31.97595, 31.44809), (31.97579, 31.44827), (31.97563, 31.44835), (31.97558, 31.44852), (31.97533, 31.44863), (31.97576, 31.44607), (31.97836, 31.45839), (31.97836, 31.45839), (31.98269, 31.43446), (31.99138, 31.43081), (32.00343, 31.40898), (32.05876, 31.36512), (32.16586, 31.31374), (32.17339, 31.30834), (32.17023, 31.30102), (32.1746, 31.30752), (32.21623, 31.28607), (32.30034, 31.27437)),
    "portsaid-bardawil": ((32.29384, 31.27506), (32.32064, 31.27343), (32.32805, 31.28084), (32.31978, 31.27114), (32.31728, 31.27052), (32.325, 31.25957), (32.32971, 31.27547), (32.32595, 31.25264), (32.34223, 31.24256), (32.34397, 31.23146), (32.37901, 31.22365), (32.40377, 31.20081), (32.44739, 31.17652), (32.4421, 31.17436), (32.46092, 31.1676), (32.4856, 31.14863), (32.48074, 31.14572), (32.48345, 31.14524), (32.48364, 31.14684), (32.48466, 31.14726), (32.48599, 31.14732), (32.50374, 31.12454), (32.50322, 31.12467), (32.50235, 31.12429), (32.50215, 31.12417), (32.50204, 31.12396), (32.50225, 31.12383), (32.50243, 31.12383), (32.50265, 31.12389), (32.50291, 31.12399), (32.50319, 31.12401), (32.50349, 31.12393), (32.50442, 31.12327), (32.50501, 31.12257), (32.51178, 31.10493), (32.51172, 31.10408), (32.51301, 31.10478), (32.5126, 31.1053), (32.51257, 31.10547), (32.50231, 31.12425), (32.50204, 31.12414), (32.5015, 31.12391), (32.4988, 31.1228), (32.49796, 31.12243), (32.49855, 31.12222), (32.49973, 31.12264), (32.50091, 31.12314), (32.5023, 31.1238), (32.50261, 31.12394), (32.50285, 31.12403), (32.50321, 31.12403), (32.50346, 31.12392), (32.50375, 31.12373), (32.50481, 31.1228), (32.50505, 31.12218), (32.5052, 31.12195), (32.5054, 31.12166), (32.50593, 31.12103), (32.50829, 31.11938), (32.51317, 31.10981), (32.52359, 31.10285), (32.52607, 31.09539), (32.55895, 31.07599), (32.61439, 31.05721), (32.69309, 31.06), (32.77312, 31.07726), (32.83342, 31.09984), (32.92262, 31.14955), (32.92887, 31.14064), (33.03002, 31.19445)),
    "bardawil-arish": ((33.02775, 31.19322), (33.07772, 31.22035), (33.11447, 31.22923), (33.18556, 31.22832), (33.27072, 31.21672), (33.27007, 31.20885), (33.28546, 31.20414), (33.36684, 31.18945), (33.41134, 31.17499), (33.44787, 31.15475), (33.42243, 31.16393), (33.46252, 31.14781), (33.46969, 31.14259), (33.45822, 31.14732), (33.48611, 31.12612), (33.4835, 31.1321), (33.50021, 31.12208), (33.55398, 31.1143), (33.68783, 31.11953), (33.80582, 31.14627)),
    "arish-rafah": ((33.79977, 31.14419), (33.84206, 31.16667), (33.82945, 31.15074), (33.84159, 31.15778), (33.84254, 31.15731), (33.84264, 31.1571), (33.84271, 31.15707), (33.8429, 31.1571), (33.843, 31.1571), (33.8431, 31.15709), (33.84326, 31.15701), (33.84331, 31.15696), (33.84335, 31.15691), (33.84334, 31.15679), (33.84327, 31.15678), (33.84317, 31.15678), (33.84293, 31.1568), (33.84274, 31.15674), (33.84274, 31.15662), (33.84278, 31.15642), (33.84287, 31.15614), (33.843, 31.15578), (33.84334, 31.15512), (33.84484, 31.15488), (33.84156, 31.15698), (33.8415, 31.15752), (33.84155, 31.15766), (33.84163, 31.15778), (33.84175, 31.15789), (33.84181, 31.15809), (33.84158, 31.16005), (33.84325, 31.15715), (33.84327, 31.15703), (33.8433, 31.1569), (33.84329, 31.1568), (33.84324, 31.15674), (33.8429, 31.15675), (33.84282, 31.15674), (33.84275, 31.15671), (33.84271, 31.15668), (33.8427, 31.15657), (33.84274, 31.15638), (33.84281, 31.15612), (33.84303, 31.1555), (33.84337, 31.15501), (33.84414, 31.15482), (33.84513, 31.15488), (33.84944, 31.15631), (33.85363, 31.15692), (33.85467, 31.15916), (33.87324, 31.15919), (34.0252, 31.2129), (34.12843, 31.26361), (34.21347, 31.31912)),
}

def _build_sectors() -> tuple[Sector, ...]:
    sectors = []
    for i, (sid, name, anchor, mid, bbox, km) in enumerate(_SECTOR_ROWS):
        nxt = _SECTOR_ROWS[i + 1][2] if i + 1 < len(_SECTOR_ROWS) else _COAST_END
        sectors.append(Sector(sid, name, anchor, mid, bbox, km,
                              _REFERENCE_POINTS.get(sid,
                                                    (anchor, mid, nxt))))
    return tuple(sectors)


SECTORS: tuple[Sector, ...] = _build_sectors()
SECTORS_BY_ID = {s.id: s for s in SECTORS}


# ---------------------------------------------------------------------------
# ترميز الإحداثيات: delta scaled 1e5
#   pts = [lon0*1e5, lat0*1e5, dlon1, dlat1, dlon2, dlat2, ...] أعداد صحيحة
# فك الترميز: مجموع تراكمي ثم قسمة على 1e5.
# ---------------------------------------------------------------------------
def encode_line(coords: Sequence[Sequence[float]]) -> list[int]:
    """[lon0*1e5, lat0*1e5, dlon1, dlat1, ...] كما في البيانات الحالية."""
    pts: list[int] = []
    prev_x = prev_y = 0
    for i, (lon, lat) in enumerate(coords):
        x = int(round(lon * COORD_SCALE))
        y = int(round(lat * COORD_SCALE))
        if i == 0:
            pts.extend([x, y])
        else:
            pts.extend([x - prev_x, y - prev_y])
        prev_x, prev_y = x, y
    return pts


def decode_line(pts: Sequence[int]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    x = y = 0
    for i in range(0, len(pts) - 1, 2):
        x += pts[i]
        y += pts[i + 1]
        out.append((x / COORD_SCALE, y / COORD_SCALE))
    return out


# ---------------------------------------------------------------------------
# الشهور والتخطيط (دوال نقية قابلة للاختبار)
# ---------------------------------------------------------------------------
def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def month_bounds(key: str) -> tuple[date, date]:
    year, month = int(key[:4]), int(key[5:7])
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def shift_month(key: str, delta: int) -> str:
    year, month = int(key[:4]), int(key[5:7])
    total = year * 12 + (month - 1) + delta
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def last_n_months(today: date, n: int = KEEP_MONTHS) -> list[str]:
    """آخر n شهرًا شاملًا الشهر الحالي، من الأحدث إلى الأقدم."""
    cur = month_key(today)
    return [shift_month(cur, -i) for i in range(n)]


def cairo_today(now_utc: Optional[datetime] = None) -> date:
    """تاريخ اليوم بتوقيت القاهرة (حدود الشهور بتوقيت مصر لا UTC)."""
    try:
        from zoneinfo import ZoneInfo

        now = now_utc or datetime.now(timezone.utc)
        return now.astimezone(ZoneInfo("Africa/Cairo")).date()
    except Exception:
        return (now_utc or datetime.now(timezone.utc)).date()


def month_is_final(meta: Optional[dict[str, Any]], key: str, today: date) -> bool:
    """هل ملف الشهر مكتمل بما يكفي فلا يُعاد حسابه؟

    الشهر الحالي: لا (يُحدَّث أسبوعيًا حتى نهايته).
    شهر سابق: نهائي إن كان مكتملًا، أو إن غطّى حتى آخر 7 أيام من الشهر
    (آخر تشغيل أسبوعي قبل نهاية الشهر) وكل القطاعات موجودة — بدل
    إعادة حساب 14 قطاعًا لأيام قليلة.
    """
    if not meta:
        return False
    if key == month_key(today):
        return False
    if meta.get("complete"):
        return True
    end_raw = meta.get("end")
    sectors = meta.get("sectors") or {}
    if not end_raw or len(sectors) < len(SECTORS):
        return False
    _, month_end = month_bounds(key)
    try:
        end = date.fromisoformat(end_raw)
    except ValueError:
        return False
    return (month_end - end).days <= 7


def plan_backfill(months_meta: dict[str, Optional[dict[str, Any]]],
                  today: date, max_sector_months: int) -> list[tuple[str, str]]:
    """قائمة (شهر، قطاع) الناقصة في أرشيف آخر 12 شهرًا، بحد آمن.

    الأولوية: الشهر السابق أولًا ثم الأحدث فالأقدم. لا يُعاد حساب شهر نهائي.
    """
    if max_sector_months <= 0:
        return []
    plan: list[tuple[str, str]] = []
    for key in last_n_months(today)[1:]:  # استبعاد الشهر الحالي
        meta = months_meta.get(key)
        if month_is_final(meta, key, today):
            continue
        existing = (meta or {}).get("sectors") or {}
        for sector in SECTORS:
            entry = existing.get(sector.id)
            if entry and entry.get("status") in ("valid", "warning"):
                continue
            plan.append((key, sector.id))
            if len(plan) >= max_sector_months:
                return plan
    return plan


def months_to_prune(existing_keys: Iterable[str], today: date) -> list[str]:
    keep = set(last_n_months(today))
    return sorted(k for k in existing_keys if k not in keep)


def validate_month_choice(month: Optional[str], today: date) -> str:
    """التحقق من شهر مختار يدويًا بصيغة YYYY-MM داخل أرشيف 12 شهرًا.

    يُرفض الشهر المستقبلي والأقدم من الأرشيف (سيُقلم فورًا) والصيغة
    الخاطئة، برسالة واضحة بدل حساب يضيع أو يفشل غامضًا.
    """
    if not month:
        raise ValueError("وضع month يتطلب --month بصيغة YYYY-MM "
                         "(مثال: --month 2026-01)")
    parts = month.split("-")
    if len(month) != 7 or len(parts) != 2 or not parts[0].isdigit() \
            or not parts[1].isdigit() or not 1 <= int(parts[1]) <= 12:
        raise ValueError(f"صيغة شهر غير صحيحة: {month!r} — "
                         "المطلوب YYYY-MM (مثال: 2026-01)")
    if month > month_key(today):
        raise ValueError(f"الشهر {month} في المستقبل؛ "
                         f"الشهر الحالي {month_key(today)}")
    keep = last_n_months(today)
    if month not in keep:
        raise ValueError(f"الشهر {month} أقدم من أرشيف آخر "
                         f"{KEEP_MONTHS} شهرًا ({keep[-1]} إلى {keep[0]}) "
                         "وسيُحذف بالتقليم؛ اختر شهرًا داخل الأرشيف")
    return month


# ---------------------------------------------------------------------------
# JSON: كتابة ذرية، ولا كتابة إن لم يتغير المحتوى (عدا الطوابع الزمنية)
# حتى لا يحدث commit أسبوعي بلا تغير حقيقي في البيانات.
# ---------------------------------------------------------------------------
_VOLATILE_KEYS = {"generatedAt", "computedAt", "lastCheckedAt"}


def _canonical(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _canonical(v) for k, v in sorted(obj.items())
                if k not in _VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_canonical(v) for v in obj]
    return obj


def content_hash(obj: Any) -> str:
    blob = json.dumps(_canonical(obj), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json_if_changed(path: Path, obj: Any) -> bool:
    """يكتب JSON مضغوطًا فقط إن تغيّر المحتوى فعليًا. يعيد True إن كُتب."""
    existing = load_json(path)
    if existing is not None and content_hash(existing) == content_hash(obj):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    tmp.replace(path)
    return True


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# عميل Planetary Computer STAC (عام) + توقيع SAS مجهول
# ---------------------------------------------------------------------------
class StacClient:
    def __init__(self) -> None:
        if requests is None:
            raise RuntimeError("requests غير مثبتة: pip install -r requirements.txt")
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "egypt-coast-shoreline/1.0"
        self._sas_token: Optional[str] = None
        self._sas_expiry: float = 0.0

    def search(self, bbox: list[float], start: date, end: date,
               max_cloud: float = MAX_CLOUD_COVER_TRIAGE,
               limit: int = 100) -> list[dict[str, Any]]:
        """بحث STAC ببيانات وصفية فقط (triage رخيص، بلا تحميل صور)."""
        body: dict[str, Any] = {
            "collections": [COLLECTION],
            "bbox": bbox,
            "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z",
            "limit": limit,
            "query": {"eo:cloud_cover": {"lt": max_cloud}},
            "sortby": [{"field": "datetime", "direction": "desc"}],
        }
        items: list[dict[str, Any]] = []
        url: Optional[str] = STAC_URL
        payload: Optional[dict[str, Any]] = body
        while url:
            resp = self.session.post(url, json=payload, timeout=60)
            resp.raise_for_status()
            data = resp.json()
            items.extend(data.get("features", []))
            url, payload = None, None
            for link in data.get("links", []):
                if link.get("rel") == "next":
                    url = link["href"]
                    payload = link.get("body") or body
                    break
            if len(items) >= 500:  # سقف أمان
                break
        return items

    def sign(self, href: str) -> str:
        """إضافة توقيع SAS العام إلى رابط أصل COG (يُجدَّد قبل انتهائه)."""
        if self._sas_token is None or time.time() > self._sas_expiry - 300:
            resp = self.session.get(SAS_TOKEN_URL, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            self._sas_token = data["token"]
            # تنسيق الانتهاء ISO؛ عند الفشل افترض ساعة واحدة
            try:
                expiry = datetime.fromisoformat(
                    data["msft:expiry"].replace("Z", "+00:00"))
                self._sas_expiry = expiry.timestamp()
            except Exception:
                self._sas_expiry = time.time() + 3600
        sep = "&" if "?" in href else "?"
        return f"{href}{sep}{self._sas_token}"


def item_datetime(item: dict[str, Any]) -> datetime:
    raw = item["properties"]["datetime"]
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def footprint_coverage(item: dict[str, Any], sector: Sector) -> float:
    """نسبة طول الخط المرجعي داخل بصمة المشهد (للفرز فقط).

    بصمة STAC هي شريط التصوير الفعلي لا حدود البلاطة، ومستطيل القطاع
    مضلل لقطاع قطري؛ لذلك تُقاس التغطية على عينات الخط المرجعي.
    مشهد يغطي جزءًا من القطاع مفيد للمركّب (وسيط per-pixel) حتى لو
    لم يغطِّ القطاع كله.
    """
    geom = item.get("geometry")
    if not geom or not HAS_GEO:
        return 1.0
    try:
        fp = shape(geom)
        ref = LineString(sector.reference)
        n = max(int(ref.length / 0.01), 10)
        pts = [ref.interpolate(i / n, normalized=True) for i in range(n + 1)]
        inside = shapely.contains(fp, np.array(pts, dtype=object))
        return float(np.mean(inside))
    except Exception:
        return 1.0


@dataclass
class Triage:
    item: dict[str, Any]
    ok: bool
    reason: str = ""

    @property
    def id(self) -> str:
        return self.item["id"]


def triage_items(items: list[dict[str, Any]], sector: Sector,
                 rejected: dict[str, Any],
                 min_coverage: float = 0.10) -> list[Triage]:
    """فرز رخيص قبل التحميل: سحب، بصمة، أصول مطلوبة، ذاكرة الرفض."""
    out: list[Triage] = []
    for item in items:
        iid = item["id"]
        props = item.get("properties", {})
        cloud = props.get("eo:cloud_cover")
        if iid in rejected:
            out.append(Triage(item, False, "rejected_before"))
        elif cloud is not None and cloud >= MAX_CLOUD_COVER_TRIAGE:
            out.append(Triage(item, False, f"cloud_cover_{cloud:.0f}"))
        elif not all(k in item.get("assets", {}) for k in ("B03", "B08", "SCL")):
            out.append(Triage(item, False, "missing_assets"))
        elif footprint_coverage(item, sector) < min_coverage:
            out.append(Triage(item, False, "footprint_coverage_low"))
        else:
            out.append(Triage(item, True))
    return out


def select_monthly_scenes(candidates: list[dict[str, Any]],
                          sector: Optional[Sector] = None,
                          cap: int = MAX_SCENES_PER_SECTOR_MONTH
                          ) -> list[dict[str, Any]]:
    """اختيار مشاهد المركّب: سحب أقل وتغطية أعلى مع تنويع التواريخ.

    درجة = نسبة السحب + عقوبة 8 نقاط لكل مشهد مختار في اليوم نفسه
    - 25×نسبة تغطية الخط المرجعي، حتى لا يهيمن يوم واحد أو مشاهد
    جزئية التغطية على الوسيط.
    """
    coverage = {it["id"]: (footprint_coverage(it, sector)
                           if sector is not None else 1.0)
                for it in candidates}
    pool = list(candidates)
    chosen: list[dict[str, Any]] = []
    per_day: dict[date, int] = {}
    while pool and len(chosen) < cap:
        def score(it: dict[str, Any]) -> float:
            day = item_datetime(it).date()
            return (it["properties"].get("eo:cloud_cover", 100)
                    + 8 * per_day.get(day, 0)
                    - 25 * coverage[it["id"]])
        best = min(pool, key=score)
        pool.remove(best)
        chosen.append(best)
        day = item_datetime(best).date()
        per_day[day] = per_day.get(day, 0) + 1
    return sorted(chosen, key=item_datetime)


# ---------------------------------------------------------------------------
# الحالة والذاكرة (data/state.json) + checkpoint لكل قطاع (.checkpoints/)
# ---------------------------------------------------------------------------
@dataclass
class State:
    path: Path
    data: dict[str, Any] = field(default_factory=dict)

    def load(self) -> "State":
        self.data = load_json(self.path, {}) or {}
        self.data.setdefault("version", SCHEMA_VERSION)
        self.data.setdefault("sectors", {})
        return self

    def sector(self, sector_id: str) -> dict[str, Any]:
        return self.data["sectors"].setdefault(sector_id, {})

    def rejected(self, sector_id: str) -> dict[str, Any]:
        return self.sector(sector_id).setdefault("rejected", {})

    def reject(self, sector_id: str, scene_id: str, reason: str) -> None:
        rej = self.rejected(sector_id)
        rej[scene_id] = {"reason": reason, "at": now_iso()}
        # تقليم الذاكرة: آخر 500 مشهد مرفوض لكل قطاع
        if len(rej) > 500:
            for key in list(rej)[:-500]:
                del rej[key]

    def save(self) -> bool:
        return write_json_if_changed(self.path, self.data)


class Checkpoints:
    """نتيجة كل قطاع تُحفظ فور انتهائها؛ --resume يتخطى المكتمل منها.

    ملفات محلية/في بيئة Actions فقط (مستثناة من Git) — الغرض الاستئناف
    بعد timeout لا النشر. الحالة الدائمة في data/state.json.
    """

    def __init__(self, base: Path, run_key: str) -> None:
        self.dir = base / run_key

    def path(self, sector_id: str) -> Path:
        return self.dir / f"{sector_id}.json"

    def save(self, sector_id: str, payload: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path(sector_id).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def load(self, sector_id: str) -> Optional[dict[str, Any]]:
        return load_json(self.path(sector_id))


# ---------------------------------------------------------------------------
# شبكة القطاع وقراءة المشاهد
# ---------------------------------------------------------------------------
def require_geo() -> None:
    if not HAS_GEO or np is None:
        raise RuntimeError(
            "المكتبات الجغرافية غير مثبتة: pip install -r requirements.txt")


class SectorGrid:
    """شبكة UTM ثابتة للقطاع (10م افتراضيًا) حول الشريط الساحلي."""

    def __init__(self, sector: Sector, resolution: int = RESOLUTION_M) -> None:
        require_geo()
        self.sector = sector
        self.resolution = resolution
        self.epsg = sector.utm_epsg
        self.to_utm = Transformer.from_crs(4326, self.epsg, always_xy=True)
        self.to_lonlat = Transformer.from_crs(self.epsg, 4326, always_xy=True)
        ref_ll = LineString(sector.reference)
        self.ref_utm = shapely_transform(self.to_utm.transform, ref_ll)
        self.strip_poly = self.ref_utm.buffer(STRIP_HALF_WIDTH_M)
        self.inner_poly = self.ref_utm.buffer(
            STRIP_HALF_WIDTH_M - STRIP_INNER_MARGIN_M)
        minx, miny, maxx, maxy = self.strip_poly.bounds
        r = resolution
        minx, miny = math.floor(minx / r) * r, math.floor(miny / r) * r
        maxx, maxy = math.ceil(maxx / r) * r, math.ceil(maxy / r) * r
        self.width = int((maxx - minx) / r)
        self.height = int((maxy - miny) / r)
        self.transform = Affine(r, 0, minx, 0, -r, maxy)
        self.strip_mask = rio_rasterize(
            [(self.strip_poly, 1)], out_shape=(self.height, self.width),
            transform=self.transform, fill=0, dtype="uint8").astype(bool)
        self.strip_pixels = int(self.strip_mask.sum())

    def line_to_lonlat(self, line: Any) -> list[tuple[float, float]]:
        ll = shapely_transform(self.to_lonlat.transform, line)
        return [(float(x), float(y)) for x, y in ll.coords]

    def line_from_lonlat(self, coords: Sequence[Sequence[float]]) -> Any:
        return shapely_transform(self.to_utm.transform, LineString(coords))


def _dilate(mask: Any, px: int) -> Any:
    out = mask.copy()
    for _ in range(px):
        shifted = out.copy()
        shifted[1:, :] |= out[:-1, :]
        shifted[:-1, :] |= out[1:, :]
        shifted[:, 1:] |= out[:, :-1]
        shifted[:, :-1] |= out[:, 1:]
        out = shifted
    return out


@dataclass
class SceneRaster:
    item: dict[str, Any]
    ndwi_i16: Any          # NDWI*1000، NODATA_I16 حيث لا بكسل صالح
    valid_fraction: float  # من بكسلات الشريط
    cloud_fraction: float  # من بكسلات الشريط (SCL سحب/ظل/سيرس)

    @property
    def id(self) -> str:
        return self.item["id"]


def _read_asset(client: StacClient, item: dict[str, Any], key: str,
                grid: SectorGrid, resampling: Any, dtype: str) -> Any:
    asset = item["assets"][key]
    dst = np.zeros((grid.height, grid.width), dtype=dtype)
    with rasterio.open(client.sign(asset["href"])) as src:
        rio_reproject(
            source=rasterio.band(src, 1), destination=dst,
            src_transform=src.transform, src_crs=src.crs,
            dst_transform=grid.transform, dst_crs=f"EPSG:{grid.epsg}",
            resampling=resampling, dst_nodata=0)
    return dst


def _reflectance(client: StacClient, item: dict[str, Any], key: str,
                 grid: SectorGrid) -> tuple[Any, Any]:
    """قراءة نطاق انعكاس مع scale/offset من بيانات STAC (BOA)."""
    dn = _read_asset(client, item, key, grid, Resampling.bilinear, "uint16")
    bands = item["assets"][key].get("raster:bands") or [{}]
    scale = float(bands[0].get("scale", 0.0001))
    offset = float(bands[0].get("offset", 0.0))
    refl = np.clip(dn.astype("float32") * scale + offset, 0.0, None)
    return refl, dn > 0


def read_scene(client: StacClient, item: dict[str, Any],
               grid: SectorGrid) -> SceneRaster:
    """تحميل نافذة الشريط فقط من B03/B08/SCL وحساب NDWI مقنّعًا بـ SCL."""
    green, green_ok = _reflectance(client, item, "B03", grid)
    nir, nir_ok = _reflectance(client, item, "B08", grid)
    scl = _read_asset(client, item, "SCL", grid, Resampling.nearest, "uint8")

    cloud = np.isin(scl, SCL_CLOUD) & grid.strip_mask
    cloud_dilated = _dilate(cloud, CLOUD_DILATE_PX)
    valid = (grid.strip_mask & np.isin(scl, SCL_VALID) & ~cloud_dilated
             & green_ok & nir_ok & ((green + nir) > 0))
    ndwi = np.full((grid.height, grid.width), NODATA_I16, dtype="int16")
    vals = (green[valid] - nir[valid]) / (green[valid] + nir[valid])
    ndwi[valid] = np.clip(np.round(vals * 1000), -1000, 1000).astype("int16")
    denom = max(grid.strip_pixels, 1)
    return SceneRaster(
        item=item, ndwi_i16=ndwi,
        valid_fraction=float(valid.sum()) / denom,
        cloud_fraction=float(cloud.sum()) / denom)


def median_composite(scenes: list[SceneRaster]) -> tuple[Any, Any]:
    """وسيط per-pixel عبر المشاهد. يعيد (ndwi float32 مع NaN, عدد المشاهدات)."""
    require_geo()
    if not scenes:
        raise ValueError("لا مشاهد للمركّب")
    height, width = scenes[0].ndwi_i16.shape
    ndwi = np.full((height, width), np.nan, dtype="float32")
    obs = np.zeros((height, width), dtype="uint8")
    chunk = 256  # تقسيم صفوف لتحديد الذاكرة مهما كبر القطاع
    for r0 in range(0, height, chunk):
        r1 = min(height, r0 + chunk)
        stack = np.stack([s.ndwi_i16[r0:r1] for s in scenes]).astype("float32")
        stack[stack == NODATA_I16] = np.nan
        obs[r0:r1] = np.sum(~np.isnan(stack), axis=0).astype("uint8")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            ndwi[r0:r1] = np.nanmedian(stack, axis=0) / 1000.0
    return ndwi, obs


# ---------------------------------------------------------------------------
# استخراج خط الشاطئ من NDWI + تنظيف المكوّنات + بوابة الجودة
# ---------------------------------------------------------------------------
@dataclass
class Extraction:
    lines_utm: list[Any]           # مقاطع LineString في UTM
    coverage: float                # بكسلات صالحة / بكسلات الشريط
    ref_covered: float             # نسبة عينات الخط المرجعي المغطاة بخط
    length_ratio: float            # طول الخط / طول المرجعي
    gaps: list[dict[str, Any]]     # فجوات موثقة على طول المرجعي
    gap_samples: list[bool] = field(default_factory=list)  # لكل عينة مرجعية
    removed_components: int = 0    # مكوّنات مائية محذوفة (بحيرات/ضفاف)
    far_inland_m: float = 0.0      # أقصى انحراف للخط جنوب المرجعي
    far_offshore_m: float = 0.0    # أقصى انحراف للخط شمال المرجعي

    @property
    def total_length_m(self) -> float:
        return sum(float(l.length) for l in self.lines_utm)


def _chaikin(coords: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(coords) < 3:
        return coords
    out = [coords[0]]
    for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
        out.append((0.75 * x1 + 0.25 * x2, 0.75 * y1 + 0.25 * y2))
        out.append((0.25 * x1 + 0.75 * x2, 0.25 * y1 + 0.75 * y2))
    out.append(coords[-1])
    return out


def _is_seaward(point: Any, grid: SectorGrid) -> bool:
    """البحر يسار اتجاه الخط المرجعي (غرب->شرق) أي شمالًا عمومًا."""
    ref = grid.ref_utm
    dist = ref.project(point)
    nearest = ref.interpolate(dist)
    ahead = ref.interpolate(min(dist + 500, ref.length))
    behind = ref.interpolate(max(dist - 500, 0))
    cross = ((ahead.x - behind.x) * (point.y - nearest.y)
             - (ahead.y - behind.y) * (point.x - nearest.x))
    return cross > 0


def _main_sea_polygon(water: Any, valid: Any, grid: SectorGrid
                      ) -> tuple[Optional[Any], int]:
    """أكبر مكوّن مائي بحري = البحر المفتوح، وعدد المكوّنات المحذوفة.

    بهذا تُحذف البحيرات الداخلية (البرلس/البردويل/إدكو...) جنوب الخط
    المرجعي، والضفاف/الجزر المنفصلة في البحر، وأي مكوّن مائي صغير.
    اليابسة الرئيسية هي ضمنيًا ما جنوب هذا المكوّن داخل الشريط.
    """
    best: Optional[Any] = None
    removed = 0
    mask = valid & grid.strip_mask
    for geom, value in rio_shapes(water, mask=mask, transform=grid.transform):
        if value != 1:
            continue
        poly = shape(geom)
        if poly.area < 200 * 200:  # مكوّنات أصغر من 200×200م ضوضاء
            removed += 1
            continue
        if not _is_seaward(poly.representative_point(), grid):
            removed += 1
            continue
        if best is None:
            best = poly
        elif poly.area > best.area:
            removed += 1
            best = poly
        else:
            removed += 1
    return best, removed


def _boundary_lines(sea: Any, grid: SectorGrid) -> list[Any]:
    """حدّ البحر المفتوح داخل الشريط (دون حواف الشريط نفسه)."""
    clipped = sea.boundary.intersection(grid.inner_poly)
    parts: list[Any] = []
    geoms = getattr(clipped, "geoms", [clipped])
    for geom in geoms:
        if geom.geom_type == "LineString" and geom.length >= MIN_SEGMENT_M:
            parts.append(geom)
        elif geom.geom_type in ("MultiLineString", "GeometryCollection"):
            parts.extend(g for g in geom.geoms
                         if g.geom_type == "LineString"
                         and g.length >= MIN_SEGMENT_M)
    merged = linemerge(MultiLineString(parts)) if parts else None
    lines: list[Any] = []
    if merged is not None:
        cand = getattr(merged, "geoms", [merged])
        for line in cand:
            if line.length < MIN_SEGMENT_M:
                continue
            simplified = line.simplify(SIMPLIFY_TOLERANCE_M,
                                       preserve_topology=True)
            coords = _chaikin([(float(x), float(y))
                               for x, y in simplified.coords])
            smooth = LineString(coords).simplify(3, preserve_topology=True)
            if smooth.length < MIN_SEGMENT_M:
                continue
            # أجزاء حدودية بعيدة عن المرجع (قنوات/بحيرات متصلة بالبحر
            # عند المصبات) ليست خط شاطئ مفتوحًا؛ وسيط بعدها > 600م.
            n = max(int(smooth.length // 200), 1)
            dists = sorted(smooth.interpolate(i * 200).distance(grid.ref_utm)
                           for i in range(n + 1))
            if dists[len(dists) // 2] <= GAP_COVER_DISTANCE_M:
                lines.append(smooth)
    return sorted(lines, key=lambda l: -l.length)


def ref_samples(grid: SectorGrid) -> list[Any]:
    ref = grid.ref_utm
    n = max(int(ref.length // REF_SAMPLE_STEP_M), 1)
    return [ref.interpolate(i * REF_SAMPLE_STEP_M) for i in range(n + 1)]


def assess_gaps(lines_utm: list[Any], grid: SectorGrid,
                reason: str) -> tuple[float, list[dict[str, Any]], list[bool]]:
    """تغطية العينات المرجعية والفجوات المتتالية الأطول من عينتين.

    كل فجوة تحمل chainage البداية/النهاية وخطها على المرجعي (إحداثيات
    lon/lat) بصيغة gaps في البيانات الحالية.
    """
    samples = ref_samples(grid)
    if lines_utm:
        multi = MultiLineString(lines_utm)
        dists = shapely.distance(np.array(samples, dtype=object), multi)
        covered = [bool(d <= GAP_COVER_DISTANCE_M) for d in dists]
    else:
        covered = [False] * len(samples)
    gaps: list[dict[str, Any]] = []
    i = 0
    while i < len(covered):
        if covered[i]:
            i += 1
            continue
        j = i
        while j < len(covered) and not covered[j]:
            j += 1
        length_m = (j - i) * REF_SAMPLE_STEP_M
        if length_m >= 2 * REF_SAMPLE_STEP_M:
            start_pt, end_pt = samples[i], samples[min(j, len(samples) - 1)]
            gaps.append({
                "lengthM": int(length_m),
                "cause": reason,
                "startChainM": int(i * REF_SAMPLE_STEP_M),
                "endChainM": int(j * REF_SAMPLE_STEP_M),
                "line": encode_line([
                    grid.to_lonlat.transform(start_pt.x, start_pt.y),
                    grid.to_lonlat.transform(end_pt.x, end_pt.y)]),
            })
        i = j
    ratio = sum(covered) / len(covered) if covered else 0.0
    return ratio, gaps, [not c for c in covered]


def extract_shoreline(ndwi: Any, valid: Any, grid: SectorGrid,
                      threshold: float = NDWI_THRESHOLD,
                      gap_reason: str = "no_valid_pixels") -> Extraction:
    water = (valid & (ndwi >= threshold)).astype("uint8")
    sea, removed = _main_sea_polygon(water, valid, grid)
    lines = _boundary_lines(sea, grid) if sea is not None else []
    coverage = float((valid & grid.strip_mask).sum()) / max(grid.strip_pixels, 1)
    ref_covered, gaps, gap_samples = assess_gaps(lines, grid, gap_reason)
    far_inland = far_offshore = 0.0
    for line in lines:
        n = max(int(line.length // 200), 1)
        for k in range(n + 1):
            pt = line.interpolate(k * 200)
            dist = pt.distance(grid.ref_utm)
            if _is_seaward(pt, grid):
                far_offshore = max(far_offshore, dist)
            else:
                far_inland = max(far_inland, dist)
    return Extraction(
        lines_utm=lines, coverage=coverage, ref_covered=ref_covered,
        length_ratio=(sum(l.length for l in lines) / grid.ref_utm.length
                      if grid.ref_utm.length else 0.0),
        gaps=gaps, gap_samples=gap_samples, removed_components=removed,
        far_inland_m=round(far_inland), far_offshore_m=round(far_offshore))


def threshold_sensitivity_m(ndwi: Any, valid: Any, grid: SectorGrid,
                            base: Extraction) -> Optional[float]:
    """وسيط إزاحة الخط عند عتبة ±0.05 (متر) — مكوّن عدم يقين."""
    if not base.lines_utm:
        return None
    base_multi = MultiLineString(base.lines_utm)
    pts: list[Any] = []
    for line in base.lines_utm:
        n = max(int(line.length // 200), 1)
        pts.extend(line.interpolate(i * 200) for i in range(n + 1))
    if not pts:
        return None
    displacements: list[float] = []
    for delta in (-THRESHOLD_SENSITIVITY, THRESHOLD_SENSITIVITY):
        alt = extract_shoreline(ndwi, valid, grid, NDWI_THRESHOLD + delta)
        if not alt.lines_utm:
            continue
        dists = shapely.distance(np.array(pts, dtype=object),
                                 MultiLineString(alt.lines_utm))
        # وسيط لا متوسط: مقاومة للمقاطع الشاذة عند المصبات العكرة
        displacements.append(float(np.median(dists)))
    if not displacements:
        return None
    return min(sum(displacements) / len(displacements), 20.0)


def quality_status(ext: Extraction) -> str:
    # الخط المرجعي تقريبي، لذا تغطيته معيار ثانوي بعد تغطية البكسلات
    # ونسبة طول الخط؛ الفجوات نفسها موثقة مهما كانت الحالة.
    if (ext.coverage >= 0.85 and ext.ref_covered >= 0.75
            and 0.75 <= ext.length_ratio <= 1.35):
        return "valid"
    if ext.coverage >= 0.60 and ext.ref_covered >= 0.50 and ext.lines_utm:
        return "warning"
    return "invalid"


def uncertainty_m(ext: Extraction, status: str, resolution: int,
                  sensitivity: Optional[float],
                  median_obs: Optional[float] = None) -> float:
    """عدم يقين أفقي تقريبي (متر): بكسل + حساسية عتبة + تغطية + مشاهدات.

    u = sqrt((0.5*res)^2 + sens^2 + (15*(1-ref_covered))^2
             + (5/sqrt(median_obs))^2)  محصورًا بين 8 و30م،
    وحالة warning لا تقل عن 15م. لا يشمل أثر المد/الموج لحظة التصوير.
    """
    sens = sensitivity if sensitivity is not None else 7.0
    obs_term = 5.0 / math.sqrt(median_obs) if median_obs else 5.0
    u = math.sqrt((0.5 * resolution) ** 2 + sens ** 2
                  + (15 * (1 - ext.ref_covered)) ** 2 + obs_term ** 2)
    u = max(8.0, min(30.0, u))
    if status == "warning":
        u = max(u, 15.0)
    return round(u, 1)


# ---------------------------------------------------------------------------
# الإخراج بنفس بنية البيانات الحالية التي تقرأها الواجهة (camelCase،
# lines كمصفوفات delta-int-1e5 مباشرة، gaps/filledSegments/meta).
# ---------------------------------------------------------------------------
ARABIC_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
                 "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def month_label_ar(month: str, end: date, complete: bool) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    name = f"{ARABIC_MONTHS[mon - 1]} {year}"
    if complete:
        return f"{name} (شهر كامل)"
    return f"{name} حتى {end.day} {ARABIC_MONTHS[mon - 1]} (شهر غير مكتمل)"


def cairo_now_iso() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Africa/Cairo")).isoformat(timespec="seconds")
    except Exception:
        return now_iso()


class Budget:
    def __init__(self, minutes: float) -> None:
        self.deadline = time.time() + minutes * 60

    def exceeded(self) -> bool:
        return time.time() > self.deadline

    def remaining_min(self) -> float:
        return max(0.0, (self.deadline - time.time()) / 60)


def _geometry_qa(ext: Extraction, status: str) -> dict[str, Any]:
    reasons = []
    if ext.removed_components:
        reasons.append(
            f"حُذف {ext.removed_components} مكوّن مائي منفصل "
            "(بحيرات داخلية/ضفاف/رغوة) قبل رسم الخط")
    passed = status != "invalid"
    reasons.append("اجتاز بوابة الجودة الهندسية: طول وأجزاء وانحراف "
                   "ضمن الحدود المعقولة" if passed else
                   "لم يجتز بوابة الجودة الهندسية أو تغطية البكسلات")
    return {
        "farInlandM": ext.far_inland_m,
        "farOffshoreM": ext.far_offshore_m,
        "fragmentCount": len(ext.lines_utm),
        "lengthRatio": round(ext.length_ratio, 3),
        "pass": passed,
        "reasonsAr": reasons,
        "removedOffshoreComponents": ext.removed_components,
        "warning": status == "warning",
    }


def _meta(ext: Extraction, status: str, uncertainty: float,
          *, date_str: str, period_start: Optional[str],
          period_end: Optional[str], period_label: Optional[str],
          source_type: str, items: list[dict[str, Any]],
          cloud_shadow_pct: float, median_obs: Optional[float],
          min_obs: Optional[float], pct_min_obs: Optional[float],
          gaps: list[dict[str, Any]]) -> dict[str, Any]:
    scene_dates = sorted({item_datetime(it).date().isoformat() for it in items})
    return {
        "date": date_str,
        "periodStart": period_start,
        "periodEnd": period_end,
        "periodLabelAr": period_label,
        "sourceType": source_type,
        "indexType": "ndwi",
        "threshold": NDWI_THRESHOLD,
        "sceneCount": len(items),
        "sceneDates": scene_dates,
        "sceneIds": [it["id"] for it in items],
        "sceneCloudCover": [round(float(it["properties"].get(
            "eo:cloud_cover", 0)), 1) for it in items],
        "passCount": len(scene_dates),
        "validCoveragePct": round(ext.coverage * 100, 1),
        "cloudShadowPct": round(cloud_shadow_pct, 1),
        "coverageRatio": round(ext.ref_covered, 3),
        "lineLengthKm": round(ext.total_length_m / 1000, 1),
        "medianValidObs": median_obs,
        "minValidObs": min_obs,
        "pctAtLeastMinObs": pct_min_obs,
        "uncertaintyM": uncertainty,
        "gatePass": status != "invalid",
        "qualityReasonsAr": [
            f"تغطية بكسلات صالحة {ext.coverage * 100:.0f}٪ من الشريط "
            f"الساحلي وتغطية خط مرجعي {ext.ref_covered * 100:.0f}٪"],
        "geometryQa": _geometry_qa(ext, status),
        "gapCount": len(gaps),
        "gapLengthM": sum(g["lengthM"] for g in gaps),
        "unfilledGapLengthM": sum(g["lengthM"] for g in gaps
                                  if not g.get("filled")),
    }


def _gap_entry(sector_id: str, kind: str, gap: dict[str, Any],
               cloud_pct: float, filled_by: Optional[dict[str, Any]] = None
               ) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": f"{sector_id}-{kind}-{gap['startChainM']}",
        "lengthM": gap["lengthM"],
        "cause": gap["cause"],
        "reasonAr": ("لا بكسلات صالحة كافية هنا (سحب/ظلال أو تصنيف "
                     "مياه غير واضح)، فلا حد يابس/بحر موثوق يُرسم."),
        "cloudPct": round(cloud_pct, 1),
        "nearThresholdPct": None,
        "filled": filled_by is not None,
        "fillDate": None, "fillPeriodStart": None, "fillPeriodEnd": None,
        "fillSceneDates": [], "fillSceneIds": [], "fillValidObs": None,
        "fillConfidence": None, "fillIncludedInStats": False,
        "startChainM": gap["startChainM"],
        "endChainM": gap["endChainM"],
        "line": gap["line"],
    }
    if filled_by:
        entry.update({
            "fillDate": filled_by.get("date"),
            "fillPeriodStart": filled_by.get("periodStart"),
            "fillPeriodEnd": filled_by.get("periodEnd"),
            "fillSceneDates": filled_by.get("sceneDates", []),
            "fillSceneIds": filled_by.get("sceneIds", []),
            "fillConfidence": filled_by.get("confidence"),
            "fillIncludedInStats": filled_by.get("includedInStats", False),
        })
    return entry


def _status_reasons(status: str, sensitivity: Optional[float],
                    uncertainty: float) -> list[str]:
    reasons = []
    if status == "invalid":
        reasons.append("لم يجتز بوابة الجودة؛ لا خط منشور لهذا القطاع "
                       "والفجوات موثقة بدل ملئها صامتًا")
    elif status == "warning":
        reasons.append("نتيجة تحذيرية: تغطية أو هندسة دون حد الصلاحية "
                       "الكاملة، تُقرأ بحذر")
    if sensitivity is not None:
        reasons.append(
            f"حساسية العتبة: تغيير عتبة NDWI بمقدار ±0.05 يزحزح الخط "
            f"وسيطًا {sensitivity:.1f} م")
    reasons.append(f"عدم اليقين التقديري ±{uncertainty:.0f} م؛ تغيّرات "
                   "أصغر منه لا تُقرأ كنحر أو ترسيب مثبت")
    return reasons


# ---------------------------------------------------------------------------
# مركّب شهري لقطاع واحد (بنية مدخل القطاع في ملف الشهر الحالي)
# ---------------------------------------------------------------------------
def compute_sector_month(client: StacClient, sector: Sector, month: str,
                         today: date, resolution: int,
                         rejected: dict[str, Any]) -> dict[str, Any]:
    start, month_end = month_bounds(month)
    end = min(month_end, today)
    complete = end >= month_end
    label = month_label_ar(month, end, complete)
    items = client.search(list(sector.bbox), start, end)
    triaged = triage_items(items, sector, rejected)
    candidates = [t.item for t in triaged if t.ok]
    chosen = select_monthly_scenes(candidates, sector)
    log(f"{sector.id} {month}: STAC {len(items)} مشهدًا، "
        f"اجتاز الفرز {len(candidates)}، اختير {len(chosen)}")
    grid = SectorGrid(sector, resolution)
    if not chosen:
        ext = Extraction([], 0.0, 0.0, 0.0,
                         assess_gaps([], grid, "no_scenes")[1], [])
        gaps = [_gap_entry(sector.id, month, g, 100.0) for g in ext.gaps]
        return {"lines": [], "gaps": gaps, "filledSegments": [],
                "meta": _meta(ext, "invalid", 30.0, date_str=end.isoformat(),
                              period_start=start.isoformat(),
                              period_end=end.isoformat(), period_label=label,
                              source_type="monthly_composite", items=[],
                              cloud_shadow_pct=100.0, median_obs=None,
                              min_obs=None, pct_min_obs=None, gaps=gaps),
                "status": "invalid",
                "statusReasonsAr": _status_reasons("invalid", None, 30.0),
                "uncertaintyM": 30.0, "thresholdSensitivityM": None,
                "nsm": None}

    rasters: list[SceneRaster] = []
    used_items: list[dict[str, Any]] = []
    for item in chosen:
        try:
            rasters.append(read_scene(client, item, grid))
            used_items.append(item)
        except Exception as exc:  # مشهد واحد فاسد لا يوقف القطاع
            log(f"  تحذير: فشل قراءة {item['id']}: {exc}")
    if not rasters:
        raise RuntimeError(f"{sector.id} {month}: فشلت قراءة كل المشاهد")

    ndwi, obs = median_composite(rasters)
    valid = ~np.isnan(ndwi)
    ext = extract_shoreline(ndwi, valid, grid,
                            gap_reason="no_valid_pixels_in_month")
    status = quality_status(ext)
    sensitivity = threshold_sensitivity_m(ndwi, valid, grid, ext)
    obs_strip = obs[grid.strip_mask]
    median_obs = float(np.median(obs_strip[obs_strip > 0])) \
        if np.any(obs_strip > 0) else None
    pct_min = round(float(np.mean(obs_strip >= 2)) * 100, 1)
    uncertainty = uncertainty_m(ext, status, resolution, sensitivity,
                                median_obs)
    gaps = [_gap_entry(sector.id, month, g, (1 - ext.coverage) * 100)
            for g in ext.gaps]
    mid_date = start + (end - start) / 2
    return {
        "lines": [encode_line(grid.line_to_lonlat(line))
                  for line in ext.lines_utm] if status != "invalid" else [],
        "gaps": gaps,
        "filledSegments": [],
        "meta": _meta(ext, status, uncertainty,
                      date_str=mid_date.isoformat(),
                      period_start=start.isoformat(),
                      period_end=end.isoformat(), period_label=label,
                      source_type="monthly_composite", items=used_items,
                      cloud_shadow_pct=(1 - ext.coverage) * 100,
                      median_obs=median_obs,
                      min_obs=int(obs_strip.min()) if obs_strip.size else None,
                      pct_min_obs=pct_min, gaps=gaps),
        "status": status,
        "statusReasonsAr": _status_reasons(status, sensitivity, uncertainty),
        "uncertaintyM": uncertainty,
        "thresholdSensitivityM": (round(sensitivity, 1)
                                  if sensitivity is not None else None),
        "nsm": None,  # يُملأ عند حساب مقاطع الشهر الحالي مقابل السابق
    }


# ---------------------------------------------------------------------------
# أحدث مشهد صالح + cascade ملء الفجوات (بنية latest.json الحالية)
# ---------------------------------------------------------------------------
def _gap_portions(fallback_lines: list[Any], grid: SectorGrid,
                  gap_samples: list[bool]) -> list[Any]:
    """أجزاء خط بديل تقع مقابل فجوات الخط الأساسي فقط."""
    if not fallback_lines or not any(gap_samples):
        return []
    samples = ref_samples(grid)
    tree = STRtree(samples)
    portions: list[Any] = []
    for line in fallback_lines:
        n = max(int(line.length // 50), 1)
        pts = [line.interpolate(i * 50) for i in range(n + 1)]
        keep: list[bool] = []
        for pt in pts:
            idx = int(tree.nearest(pt))
            keep.append(bool(gap_samples[idx])
                        and pt.distance(samples[idx]) <= STRIP_HALF_WIDTH_M)
        run: list[Any] = []
        for pt, k in zip(pts, keep):
            if k:
                run.append(pt)
            else:
                if len(run) >= 5:
                    seg = LineString([(p.x, p.y) for p in run])
                    if seg.length >= 200:
                        portions.append(seg.simplify(5, preserve_topology=True))
                run = []
        if len(run) >= 5:
            seg = LineString([(p.x, p.y) for p in run])
            if seg.length >= 200:
                portions.append(seg.simplify(5, preserve_topology=True))
    return portions


def _merge_pass(rasters: list[SceneRaster], grid: SectorGrid,
                items: list[dict[str, Any]]) -> SceneRaster:
    """دمج بلاطات مرور واحد (نفس لحظة التصوير) في راستر واحد."""
    if len(rasters) == 1:
        return rasters[0]
    ndwi, _obs = median_composite(rasters)
    merged = np.where(np.isnan(ndwi), NODATA_I16,
                      np.clip(np.round(ndwi * 1000), -1000, 1000)).astype("int16")
    valid_frac = float(np.mean(~np.isnan(ndwi[grid.strip_mask])))
    cloud_frac = float(np.mean([r.cloud_fraction for r in rasters]))
    return SceneRaster(item=items[0], ndwi_i16=merged,
                       valid_fraction=valid_frac, cloud_fraction=cloud_frac)


def _single_scene_extraction(raster: SceneRaster, grid: SectorGrid
                             ) -> tuple[Extraction, Any, Any]:
    ndwi = np.where(raster.ndwi_i16 == NODATA_I16, np.nan,
                    raster.ndwi_i16.astype("float32") / 1000.0)
    valid = ~np.isnan(ndwi)
    ext = extract_shoreline(ndwi, valid, grid,
                            gap_reason="cloud_or_no_valid_pixels")
    return ext, ndwi, valid


def _group_passes(items: list[dict[str, Any]]
                  ) -> list[list[dict[str, Any]]]:
    """تجميع بلاطات المرور الواحد (نفس الدقيقة) الأحدث أولًا."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        key = item_datetime(item).strftime("%Y-%m-%dT%H:%M")
        groups.setdefault(key, []).append(item)
    return [groups[k] for k in sorted(groups, reverse=True)]


def compute_sector_latest(client: StacClient, sector: Sector, today: date,
                          resolution: int, state: State,
                          current_month_entry: Optional[dict[str, Any]],
                          budget: Budget) -> Optional[dict[str, Any]]:
    """مدخل latest جديد فقط إن ظهر مرور صالح أحدث، وإلا None.

    cascade: adjacent_scene -> short_composite 7/14/30 ->
    monthly_composite (وردي متقطع، خارج الإحصاء) -> فجوة موثقة.
    """
    sec_state = state.sector(sector.id)
    last_dt_raw = sec_state.get("last_latest_scene_datetime")
    start = (datetime.fromisoformat(last_dt_raw).date() if last_dt_raw
             else today - timedelta(days=LATEST_LOOKBACK_DAYS))
    items = client.search(list(sector.bbox), start, today)
    rejected = state.rejected(sector.id)
    triaged = triage_items(items, sector, rejected)
    candidates = [t.item for t in triaged if t.ok]
    if last_dt_raw:
        last_dt = datetime.fromisoformat(last_dt_raw)
        candidates = [c for c in candidates if item_datetime(c) > last_dt]
    passes = _group_passes(candidates)
    log(f"{sector.id} latest: {len(items)} مشهدًا منذ {start}، "
        f"مرورات مرشحة جديدة {len(passes)}")
    checked_ids = [it["id"] for it in candidates]
    if not passes:
        sec_state["last_checked_scene_ids"] = checked_ids[:50]
        return None

    grid = SectorGrid(sector, resolution)
    cache: dict[str, SceneRaster] = {}

    def get_raster(item: dict[str, Any]) -> SceneRaster:
        if item["id"] not in cache:
            cache[item["id"]] = read_scene(client, item, grid)
        return cache[item["id"]]

    def read_pass(pass_items: list[dict[str, Any]]
                  ) -> tuple[SceneRaster, list[dict[str, Any]]]:
        rasters, used = [], []
        for item in pass_items[:6]:
            try:
                rasters.append(get_raster(item))
                used.append(item)
            except Exception as exc:
                state.reject(sector.id, item["id"],
                             f"read_failed:{exc}"[:120])
        if not rasters:
            raise RuntimeError("فشلت قراءة كل بلاطات المرور")
        return _merge_pass(rasters, grid, used), used

    primary_items: list[dict[str, Any]] = []
    primary_ext: Optional[Extraction] = None
    primary_raster: Optional[SceneRaster] = None
    attempts = 0
    for pass_items in passes:
        if attempts >= LATEST_MAX_DOWNLOAD_ATTEMPTS or budget.exceeded():
            break
        attempts += 1
        try:
            raster, used = read_pass(pass_items)
        except Exception:
            continue
        ext, _, _ = _single_scene_extraction(raster, grid)
        if ext.coverage >= 0.60 and ext.ref_covered >= 0.50 and ext.lines_utm:
            primary_items, primary_ext, primary_raster = used, ext, raster
            break
        for item in used:
            state.reject(sector.id, item["id"],
                         f"quality_gate:coverage={ext.coverage:.2f},"
                         f"ref_covered={ext.ref_covered:.2f}")
        log(f"  رُفض مرور {item_datetime(used[0]).date()} ببوابة الجودة "
            f"(coverage={ext.coverage:.2f} ref={ext.ref_covered:.2f})")
    sec_state["last_checked_scene_ids"] = checked_ids[:50]
    if primary_ext is None or primary_raster is None:
        return None

    primary_date = item_datetime(primary_items[0]).date()
    initial_gaps = list(primary_ext.gaps)
    all_lines = list(primary_ext.lines_utm)
    _, _, gap_samples = assess_gaps(all_lines, grid, "gap")
    filled: list[dict[str, Any]] = []
    substitutions: list[str] = []

    def apply_fill(lines: list[Any], source_type: str, date_str: str,
                   period_start: Optional[str], period_end: Optional[str],
                   fill_items: list[dict[str, Any]], confidence: str,
                   included: bool) -> None:
        nonlocal gap_samples
        portions = _gap_portions(lines, grid, gap_samples)
        for portion in portions:
            filled.append({
                "gapId": None,  # يُربط بأقرب فجوة أدناه إن أمكن
                "sourceType": source_type,
                "date": date_str,
                "periodStart": period_start,
                "periodEnd": period_end,
                "sceneDates": sorted({item_datetime(it).date().isoformat()
                                       for it in fill_items}),
                "sceneIds": [it["id"] for it in fill_items],
                "validObs": None,
                "confidence": confidence,
                "includedInStats": included,
                "lengthM": int(portion.length),
                "line": encode_line(grid.line_to_lonlat(portion)),
            })
            all_lines.append(portion)
        if portions:
            total = sum(int(p.length) for p in portions)
            substitutions.append(
                f"كُمّلت {len(portions)} أجزاء بطول إجمالي {total} م "
                f"من مصدر {source_type} ({date_str})"
                + ("" if included else
                   "؛ مرسومة ورديًا متقطعًا ولا تدخل الإحصاء"))
            _, _, gap_samples = assess_gaps(all_lines, grid, "gap")

    # 1) مرور مجاور زمنيًا
    if any(gap_samples) and not budget.exceeded():
        adj_start = primary_date - timedelta(days=ADJACENT_WINDOW_DAYS)
        adj_end = min(today, primary_date + timedelta(days=ADJACENT_WINDOW_DAYS))
        adj_items = client.search(list(sector.bbox), adj_start, adj_end)
        adj = [t.item for t in triage_items(adj_items, sector, rejected)
               if t.ok and t.id not in {i["id"] for i in primary_items}]
        adj_passes = _group_passes(adj)
        adj_passes.sort(key=lambda p: abs(
            (item_datetime(p[0]).date() - primary_date).days))
        for pass_items in adj_passes[:2]:
            if not any(gap_samples) or budget.exceeded():
                break
            try:
                raster, used = read_pass(pass_items)
                ext, _, _ = _single_scene_extraction(raster, grid)
            except Exception:
                continue
            apply_fill(ext.lines_utm, "adjacent_scene",
                       item_datetime(used[0]).date().isoformat(),
                       None, None, used, "high", True)

    # 2) مركّب قصير 7 -> 14 -> 30 يومًا
    for days in SHORT_COMPOSITE_DAYS:
        if not any(gap_samples) or budget.exceeded():
            break
        win_start = primary_date - timedelta(days=days - 1)
        win_items = client.search(list(sector.bbox), win_start, primary_date)
        win = [t.item for t in triage_items(win_items, sector, rejected)
               if t.ok]
        win = select_monthly_scenes(win, sector, cap=8)
        rasters, used = [], []
        for item in win:
            try:
                rasters.append(get_raster(item))
                used.append(item)
            except Exception:
                continue
        if not rasters:
            continue
        ndwi, _obs = median_composite(rasters)
        ext = extract_shoreline(ndwi, ~np.isnan(ndwi), grid)
        apply_fill(ext.lines_utm, "short_composite",
                   primary_date.isoformat(), win_start.isoformat(),
                   primary_date.isoformat(), used, "medium", True)

    # 3) ملء من مركّب الشهر الحالي (خارج الإحصاء)
    if any(gap_samples) and current_month_entry:
        month_lines = [grid.line_from_lonlat(decode_line(line))
                       for line in current_month_entry.get("lines", [])
                       if len(line) >= 4]
        meta = current_month_entry.get("meta") or {}
        apply_fill(month_lines, "monthly_composite",
                   meta.get("periodEnd") or primary_date.isoformat(),
                   meta.get("periodStart"), meta.get("periodEnd"),
                   [], "low", False)
        # مشاهد المركّب الشهري تُنسب من meta الشهر
        for seg in filled:
            if seg["sourceType"] == "monthly_composite" and not seg["sceneIds"]:
                seg["sceneIds"] = meta.get("sceneIds", [])
                seg["sceneDates"] = meta.get("sceneDates", [])

    # 4) الفجوات: الممتلئة تُعلَّم، والمتبقية موثقة بلا خط
    ref_covered, final_gaps, _ = assess_gaps(
        all_lines, grid, "no_valid_pixel_after_cascade")
    gap_entries: list[dict[str, Any]] = []
    for gap in initial_gaps:
        still_open = any(gap["startChainM"] < fg["endChainM"]
                         and fg["startChainM"] < gap["endChainM"]
                         for fg in final_gaps)
        fill_info = filled[0] if (filled and not still_open) else None
        gap_entries.append(_gap_entry(
            sector.id, "latest", gap,
            primary_raster.cloud_fraction * 100, fill_info))
    for seg in filled:  # ربط كل جزء مكمّل بأول فجوة ممتلئة
        filled_gaps = [g for g in gap_entries if g["filled"]]
        seg["gapId"] = filled_gaps[0]["id"] if filled_gaps else None

    status = "valid" if (primary_ext.coverage >= 0.85
                         and ref_covered >= 0.90) else "warning"
    sensitivity = None
    try:
        _, ndwi_p, valid_p = _single_scene_extraction(primary_raster, grid)
        sensitivity = threshold_sensitivity_m(ndwi_p, valid_p, grid,
                                             primary_ext)
    except Exception:
        pass
    uncertainty = uncertainty_m(primary_ext, status, resolution, sensitivity)
    sec_state["last_latest_scene_id"] = primary_items[0]["id"]
    sec_state["last_latest_scene_datetime"] = \
        item_datetime(primary_items[0]).isoformat()
    rejected_recent = [sid for sid in checked_ids
                       if sid in state.rejected(sector.id)]
    return {
        "lines": [encode_line(grid.line_to_lonlat(line))
                  for line in primary_ext.lines_utm],
        "gaps": gap_entries,
        "filledSegments": filled,
        "meta": _meta(primary_ext, status, uncertainty,
                      date_str=primary_date.isoformat(),
                      period_start=None, period_end=None, period_label=None,
                      source_type="single_scene", items=primary_items,
                      cloud_shadow_pct=primary_raster.cloud_fraction * 100,
                      median_obs=None, min_obs=None, pct_min_obs=None,
                      gaps=gap_entries),
        "status": status,
        "statusReasonsAr": _status_reasons(status, sensitivity, uncertainty),
        "substitutionsAr": substitutions,
        "checkOutcomeAr": (
            f"آخر استخراج: مشهد {primary_date.isoformat()} "
            f"({len(primary_items)} مشهد، سحب/ظلال بالممر "
            f"{primary_raster.cloud_fraction * 100:.1f}٪)"),
        "computedAt": now_iso(),
        "lastCheckedAt": now_iso(),
        "lastCheckedSceneIds": checked_ids[:50],
        "lastRejectedDate": (primary_date.isoformat()
                             if rejected_recent else None),
        "lastRejectedSceneIds": rejected_recent[:50],
        "uncertaintyM": uncertainty,
        "thresholdSensitivityM": (round(sensitivity, 1)
                                  if sensitivity is not None else None),
    }


# ---------------------------------------------------------------------------
# مقاطع NSM بصيغة البيانات الحالية:
# [sectorIndex, chainM, lonCur*1e5, latCur*1e5, lonPrev*1e5, latPrev*1e5, nsmM]
# الموجب = تقدّم نحو البحر (ترسيب)، السالب = تراجع (نحر).
# ---------------------------------------------------------------------------
def _signed_offset(transect: Any, center: Any, normal: tuple[float, float],
                   shoreline: Any) -> Optional[tuple[float, Any]]:
    inter = transect.intersection(shoreline)
    points: list[Any] = []
    for geom in getattr(inter, "geoms", [inter]):
        if geom.is_empty:
            continue
        if geom.geom_type == "Point":
            points.append(geom)
        elif geom.geom_type in ("MultiPoint", "GeometryCollection"):
            points.extend(g for g in geom.geoms
                          if g.geom_type == "Point" and not g.is_empty)
        elif geom.geom_type in ("LineString", "MultiLineString"):
            points.append(geom.representative_point())
    if not points:
        return None
    scored = [((p.x - center.x) * normal[0] + (p.y - center.y) * normal[1], p)
              for p in points]
    return min(scored, key=lambda t: abs(t[0]))


def compute_transects(sector_index: int, sector: Sector,
                      entry_cur: dict[str, Any],
                      entry_prev: dict[str, Any],
                      resolution: int) -> list[list[Any]]:
    """مقاطع قطاع واحد كل 200م؛ filledSegments لا تدخل المقارنة."""
    require_geo()
    cur_coords = [decode_line(line) for line in entry_cur.get("lines", [])
                  if len(line) >= 4]
    prev_coords = [decode_line(line) for line in entry_prev.get("lines", [])
                   if len(line) >= 4]
    if not cur_coords or not prev_coords:
        return []
    grid = SectorGrid(sector, resolution)
    cur = MultiLineString([grid.line_from_lonlat(c) for c in cur_coords])
    prev = MultiLineString([grid.line_from_lonlat(c) for c in prev_coords])
    ref = grid.ref_utm
    out: list[list[Any]] = []
    n = int(ref.length // TRANSECT_STEP_M)
    for i in range(n + 1):
        dist = i * TRANSECT_STEP_M
        center = ref.interpolate(dist)
        ahead = ref.interpolate(min(dist + 50, ref.length))
        behind = ref.interpolate(max(dist - 50, 0))
        tx, ty = ahead.x - behind.x, ahead.y - behind.y
        norm = math.hypot(tx, ty) or 1.0
        normal = (-ty / norm, tx / norm)  # يسار الغرب->الشرق = البحر
        if not _is_seaward(Point(center.x + normal[0] * 100,
                                 center.y + normal[1] * 100), grid):
            normal = (-normal[0], -normal[1])
        transect = LineString([
            (center.x - normal[0] * TRANSECT_HALF_LENGTH_M,
             center.y - normal[1] * TRANSECT_HALF_LENGTH_M),
            (center.x + normal[0] * TRANSECT_HALF_LENGTH_M,
             center.y + normal[1] * TRANSECT_HALF_LENGTH_M)])
        hit_cur = _signed_offset(transect, center, normal, cur)
        hit_prev = _signed_offset(transect, center, normal, prev)
        if hit_cur is None or hit_prev is None:
            continue
        lon_cur, lat_cur = grid.to_lonlat.transform(hit_cur[1].x, hit_cur[1].y)
        lon_prev, lat_prev = grid.to_lonlat.transform(hit_prev[1].x,
                                                      hit_prev[1].y)
        out.append([sector_index, int(dist),
                    int(round(lon_cur * COORD_SCALE)),
                    int(round(lat_cur * COORD_SCALE)),
                    int(round(lon_prev * COORD_SCALE)),
                    int(round(lat_prev * COORD_SCALE)),
                    round(hit_cur[0] - hit_prev[0], 1)])
    return out


def nsm_summary(rows: list[list[Any]], days_between: int) -> Optional[dict[str, Any]]:
    if not rows or days_between <= 0:
        return None
    values = sorted(r[6] for r in rows)
    median = values[len(values) // 2] if len(values) % 2 else \
        (values[len(values) // 2 - 1] + values[len(values) // 2]) / 2
    q1 = values[len(values) // 4]
    q3 = values[(3 * len(values)) // 4]
    return {"daysBetween": days_between,
            "eprMPerYear": round(median / days_between * 365, 2),
            "iqrM": round(q3 - q1, 1),
            "medianM": round(median, 1),
            "transects": len(rows)}


# ---------------------------------------------------------------------------
# ملفات البيانات والفهرس (نفس بنية index.json الحالي)
# ---------------------------------------------------------------------------
class DataStore:
    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir
        self.months_dir = data_dir / "months"
        self.transects_dir = data_dir / "transects"

    def month_path(self, month: str) -> Path:
        return self.months_dir / f"{month}.json"

    def load_month(self, month: str) -> Optional[dict[str, Any]]:
        return load_json(self.month_path(month))

    def existing_months(self) -> list[str]:
        if not self.months_dir.exists():
            return []
        return sorted(p.stem for p in self.months_dir.glob("*.json")
                      if len(p.stem) == 7)

    def save_month(self, month: str, payload: dict[str, Any]) -> bool:
        return write_json_if_changed(self.month_path(month), payload)

    def load_latest(self) -> dict[str, Any]:
        return load_json(self.dir / "latest.json", {}) or {}

    def save_latest(self, payload: dict[str, Any]) -> bool:
        return write_json_if_changed(self.dir / "latest.json", payload)

    def transects_path(self, cur: str, prev: str) -> Path:
        return self.transects_dir / f"{cur}__{prev}.json"

    def prune(self, today: date) -> list[str]:
        """الاحتفاظ بآخر 12 شهرًا؛ حذف الأقدم ومقاطع شهور خارج الأرشيف.

        ملفات المقاطع التي طرفاها داخل الأرشيف تبقى (مثل مقاطع شهر
        مختار يدويًا مقابل الشهر الحالي)، فلا يمحوها تقليم أسبوعي.
        """
        removed: list[str] = []
        for key in months_to_prune(self.existing_months(), today):
            self.month_path(key).unlink(missing_ok=True)
            removed.append(key)
        keep = set(last_n_months(today))
        if self.transects_dir.exists():
            for path in self.transects_dir.glob("*.json"):
                pair = path.stem.split("__")
                if len(pair) != 2 or pair[0] not in keep \
                        or pair[1] not in keep:
                    path.unlink(missing_ok=True)
                    removed.append(path.name)
        return removed

    def build_index(self, today: date) -> dict[str, Any]:
        cur = month_key(today)
        prev = shift_month(cur, -1)
        months_meta = []
        for key in sorted(self.existing_months(), reverse=True):
            meta = self.load_month(key) or {}
            months_meta.append({
                "id": key,
                "labelAr": meta.get("labelAr") or month_label_ar(
                    key, month_bounds(key)[1], bool(meta.get("complete"))),
                "start": meta.get("start") or month_bounds(key)[0].isoformat(),
                "end": meta.get("end") or month_bounds(key)[1].isoformat(),
                "complete": bool(meta.get("complete")),
                "file": f"data/months/{key}.json",
            })
        latest = self.load_latest()
        latest_sectors: dict[str, Any] = {}
        for sector in SECTORS:
            entry = (latest.get("sectors") or {}).get(sector.id)
            if not entry:
                continue
            meta = entry.get("meta") or {}
            latest_sectors[sector.id] = {
                "date": meta.get("date"),
                "status": entry.get("status"),
                "sceneCount": meta.get("sceneCount"),
                "cloudShadowPct": meta.get("cloudShadowPct"),
                "validCoveragePct": meta.get("validCoveragePct"),
                "gapCount": meta.get("gapCount"),
                "unfilledGapLengthM": meta.get("unfilledGapLengthM"),
                "uncertaintyM": entry.get("uncertaintyM",
                                           meta.get("uncertaintyM")),
            }
        cur_meta = self.load_month(cur) or {}
        cur_sectors = cur_meta.get("sectors") or {}
        coverage = {"invalid": 0, "missing": 0, "total": len(SECTORS),
                    "valid": 0, "warning": 0}
        for sector in SECTORS:
            entry = cur_sectors.get(sector.id)
            if not entry:
                coverage["missing"] += 1
            elif entry.get("status") in coverage:
                coverage[entry["status"]] += 1
        transects: dict[str, str] = {}
        if self.transects_dir.exists():
            for path in sorted(self.transects_dir.glob("*.json")):
                pair = path.stem.split("__")
                if len(pair) == 2 and all(len(p) == 7 for p in pair):
                    transects[path.stem] = f"data/transects/{path.name}"
        return {
            "title": "خط شاطئ الساحل المصري – السلوم إلى رفح",
            "generatedAt": cairo_now_iso(),
            "currentMonth": cur,
            "months": months_meta,
            "latest": {"file": "data/latest.json", "sectors": latest_sectors},
            "transects": transects,
            "sectors": [{"anchor": list(s.anchor), "bbox": list(s.bbox),
                         "id": s.id, "km": s.km, "mid": list(s.mid),
                         "name": s.name} for s in SECTORS],
            "coverage": coverage,
            "settings": {"indexType": "ndwi", "smoothing": False},
            "coordinateEncoding": "delta-int-1e5",
        }


def month_payload(month: str, today: date,
                  sectors: dict[str, Any]) -> dict[str, Any]:
    start, month_end = month_bounds(month)
    end = min(month_end, today)
    complete = end >= month_end
    return {"id": month,
            "labelAr": month_label_ar(month, end, complete),
            "start": start.isoformat(), "end": end.isoformat(),
            "complete": complete, "sectors": sectors}


# ---------------------------------------------------------------------------
# التنسيق: تشغيل أسبوعي / شهر حالي / أحدث / استكمال أرشيف
# ---------------------------------------------------------------------------
@dataclass
class RunConfig:
    mode: str = "weekly"
    sector_ids: Optional[list[str]] = None
    month: Optional[str] = None
    max_backfill_sector_months: int = 7
    time_budget_min: float = 240.0
    resolution: int = RESOLUTION_M
    data_dir: Path = DEFAULT_DATA_DIR
    checkpoint_dir: Path = DEFAULT_CHECKPOINT_DIR
    resume: bool = False
    force: bool = False
    dry_run: bool = False


def _sectors(cfg: RunConfig) -> list[Sector]:
    if not cfg.sector_ids:
        return list(SECTORS)
    return [SECTORS_BY_ID[s] for s in cfg.sector_ids]


def update_month_sectors(client: StacClient, store: DataStore, state: State,
                         cfg: RunConfig, month: str,
                         sector_ids: list[str], today: date,
                         budget: Budget, checkpoints: Checkpoints
                         ) -> dict[str, Any]:
    """حساب قطاعات شهر واحد مع checkpoint لكل قطاع وحفظ تدريجي."""
    existing = store.load_month(month) or {}
    sectors: dict[str, Any] = dict(existing.get("sectors") or {})
    for sector_id in sector_ids:
        sector = SECTORS_BY_ID[sector_id]
        ck_key = f"{month}_{sector_id}"
        if cfg.resume:
            cached = checkpoints.load(ck_key)
            if cached:
                sectors[sector_id] = cached
                log(f"{month} {sector_id}: من checkpoint")
                continue
        if budget.exceeded():
            log(f"انتهت ميزانية الوقت؛ تأجيل {month} {sector_id} "
                "وما بعده للتشغيل التالي")
            state.sector(sector_id)["pending"] = f"{month}:{sector_id}"
            break
        try:
            entry = compute_sector_month(
                client, sector, month, today, cfg.resolution,
                state.rejected(sector_id))
        except Exception as exc:
            log(f"خطأ في {month} {sector_id}: {exc} — يُترك للتشغيل التالي")
            state.sector(sector_id)["pending"] = f"{month}:{sector_id}"
            continue
        # الحفاظ على ملخص NSM السابق حتى يُعاد حساب المقاطع
        if sector_id in sectors and sectors[sector_id].get("nsm"):
            entry["nsm"] = sectors[sector_id]["nsm"]
        sectors[sector_id] = entry
        checkpoints.save(ck_key, entry)
        state.sector(sector_id).pop("pending", None)
        store.save_month(month, month_payload(month, today, sectors))
        log(f"{month} {sector_id}: {entry['status']} "
            f"coverage={entry['meta'].get('validCoveragePct')}٪ "
            f"uncertainty={entry.get('uncertaintyM')}م")
    store.save_month(month, month_payload(month, today, sectors))
    return sectors


def update_pair_transects(store: DataStore, cfg: RunConfig, cur: str,
                          prev: str, today: date,
                          sector_ids: Optional[list[str]] = None) -> int:
    """مقاطع NSM لزوج شهرين (cur مقابل prev) وحفظها.

    عند تحديد قطاعات بعينها تُستبدل مقاطعها فقط وتبقى مقاطع باقي
    القطاعات من الملف الموجود. ملخص nsm داخل ملف الشهر cur يُحدَّث
    فقط إن كان prev هو الشهر السابق مباشرة (دلالة الملخص الحالية)،
    فلا يُكتب فوق ملخص شهر حالي بمقارنة أبعد.
    """
    cur_meta = store.load_month(cur) or {}
    prev_meta = store.load_month(prev) or {}
    if not cur_meta or not prev_meta:
        return 0
    cur_sectors = dict(cur_meta.get("sectors") or {})
    prev_sectors = prev_meta.get("sectors") or {}
    wanted = set(sector_ids) if sector_ids else None
    existing_rows: list[list[Any]] = []
    if wanted is not None:
        existing = load_json(store.transects_path(cur, prev), {}) or {}
        wanted_idx = {i for i, s in enumerate(SECTORS) if s.id in wanted}
        existing_rows = [r for r in existing.get("transects", [])
                         if r and r[0] not in wanted_idx]
    cur_start, cur_month_end = month_bounds(cur)
    prev_start, prev_end = month_bounds(prev)
    cur_end = min(cur_month_end, today)
    days_between = ((cur_start + (cur_end - cur_start) / 2)
                    - (prev_start + (prev_end - prev_start) / 2)).days
    new_rows: list[list[Any]] = []
    for idx, sector in enumerate(SECTORS):
        if wanted is not None and sector.id not in wanted:
            continue
        entry_cur = cur_sectors.get(sector.id)
        entry_prev = prev_sectors.get(sector.id)
        if not entry_cur or not entry_prev:
            continue
        if entry_cur.get("status") == "invalid" or \
                entry_prev.get("status") == "invalid":
            continue
        rows = compute_transects(idx, sector, entry_cur, entry_prev,
                                 cfg.resolution)
        if rows:
            new_rows.extend(rows)
            if prev == shift_month(cur, -1):
                entry_cur["nsm"] = nsm_summary(rows, days_between)
    all_rows = existing_rows + new_rows
    if not all_rows:
        return 0
    all_rows.sort(key=lambda r: (r[0], r[1]))
    write_json_if_changed(
        store.transects_path(cur, prev),
        {"currentMonth": cur, "comparisonMonth": prev,
         "spacingM": TRANSECT_STEP_M, "transects": all_rows})
    if prev == shift_month(cur, -1) and new_rows:
        store.save_month(cur, month_payload(cur, today, cur_sectors))
    log(f"مقاطع NSM {cur} مقابل {prev}: {len(all_rows)} مقطعًا")
    return len(all_rows)


def run(cfg: RunConfig) -> int:
    today = cairo_today()
    cur_month = month_key(today)
    prev_month = shift_month(cur_month, -1)
    client = StacClient()
    store = DataStore(cfg.data_dir)
    state = State(cfg.data_dir / "state.json").load()
    budget = Budget(cfg.time_budget_min)
    checkpoints = Checkpoints(cfg.checkpoint_dir,
                              f"{today.isoformat()}-{cfg.mode}")
    sectors = _sectors(cfg)
    log(f"الوضع={cfg.mode} اليوم(القاهرة)={today} الشهر الحالي={cur_month} "
        f"قطاعات={len(sectors)} ميزانية={cfg.time_budget_min:.0f}د")

    if cfg.dry_run:
        return dry_run(client, cfg, sectors, today, state)

    require_geo()
    current_entries: dict[str, Any] = {}

    # 1) مركّب الشهر الحالي أسبوعيًا — عند تغير الشهر يصبح السابق
    #    أرشيفًا تلقائيًا لأن ملفه موجود، ويبدأ شهر جديد هنا.
    if cfg.mode in ("weekly", "current-month", "all"):
        month = cfg.month or cur_month
        current_entries = update_month_sectors(
            client, store, state, cfg, month,
            [s.id for s in sectors], today, budget, checkpoints)

    # 1ب) شهر معين مختار يدويًا (تجربة/استكمال): مركّب ذلك الشهر
    #     للقطاعات المختارة أو الكل، ثم مقاطعه مقابل السابق ومقاطع
    #     الشهر التالي مقابله إن وُجد ملفاهما. لا latest ولا backfill،
    #     فلا تُمس بيانات شهور أخرى.
    if cfg.mode == "month":
        month = validate_month_choice(cfg.month, today)
        sector_ids = [s.id for s in sectors]
        update_month_sectors(client, store, state, cfg, month,
                             sector_ids, today, budget, checkpoints)
        only = sector_ids if cfg.sector_ids else None
        update_pair_transects(store, cfg, month, shift_month(month, -1),
                              today, only)
        nxt = shift_month(month, 1)
        if nxt <= cur_month:
            update_pair_transects(store, cfg, nxt, month, today, only)
        # مقاطع الشهر الحالي مقابل الشهر المختار (ما تعرضه الواجهة
        # عند اختيار هذا الشهر للمقارنة)
        if month < cur_month and month != shift_month(cur_month, -1):
            update_pair_transects(store, cfg, cur_month, month,
                                  today, only)

    # 2) أحدث مشهد صالح لكل قطاع (فقط عند مرور جديد صالح)
    if cfg.mode in ("weekly", "latest", "all"):
        if not current_entries:
            current_entries = (store.load_month(cur_month) or {}).get(
                "sectors") or {}
        latest = store.load_latest()
        latest_sectors: dict[str, Any] = dict(latest.get("sectors") or {})
        for sector in sectors:
            if budget.exceeded():
                log("انتهت ميزانية الوقت قبل إكمال latest")
                break
            try:
                entry = compute_sector_latest(
                    client, sector, today, cfg.resolution, state,
                    current_entries.get(sector.id), budget)
            except Exception as exc:
                log(f"خطأ latest {sector.id}: {exc}")
                entry = None
            if entry is not None:
                latest_sectors[sector.id] = entry
                log(f"{sector.id} latest: {entry['meta']['date']} "
                    f"{entry['status']} فجوات={len(entry['gaps'])} "
                    f"مكمّلة={len(entry['filledSegments'])}")
            store.save_latest({"id": "latest",
                               "labelAr": "آخر استخراج Sentinel-2",
                               "sectors": latest_sectors})
            state.save()

    # 3) استكمال أرشيف آخر 12 شهرًا تدريجيًا بحد آمن
    if cfg.mode in ("weekly", "backfill", "all") and not cfg.sector_ids:
        months_meta = {key: store.load_month(key)
                       for key in last_n_months(today)}
        plan = plan_backfill(months_meta, today,
                             cfg.max_backfill_sector_months)
        if plan:
            log(f"استكمال أرشيف: {len(plan)} قطاع-شهر "
                f"(حد {cfg.max_backfill_sector_months})")
        by_month: dict[str, list[str]] = {}
        for month, sector_id in plan:
            by_month.setdefault(month, []).append(sector_id)
        for month, sector_ids in by_month.items():
            if budget.exceeded():
                log("انتهت ميزانية الوقت قبل إكمال استكمال الأرشيف")
                break
            update_month_sectors(client, store, state, cfg, month,
                                 sector_ids, today, budget, checkpoints)

    # 4) مقاطع NSM وملخصها: الشهر الحالي مقابل السابق
    if cfg.mode in ("weekly", "all") and not cfg.sector_ids:
        update_pair_transects(store, cfg, cur_month, prev_month, today)

    # 5) تقليم الأرشيف + الفهرس + الحالة
    removed = store.prune(today)
    if removed:
        log(f"حُذف من الأرشيف (أقدم من 12 شهرًا): {removed}")
    write_json_if_changed(cfg.data_dir / "index.json",
                          store.build_index(today))
    state.save()
    log(f"انتهى. الوقت المتبقي من الميزانية: {budget.remaining_min():.0f}د")
    return 0


def dry_run(client: StacClient, cfg: RunConfig, sectors: list[Sector],
            today: date, state: State) -> int:
    """فحص STAC خفيف: بحث وفرز بيانات وصفية فقط، بلا تحميل وبلا كتابة."""
    month = validate_month_choice(cfg.month, today) \
        if cfg.mode == "month" else (cfg.month or month_key(today))
    start, month_end = month_bounds(month)
    end = min(month_end, today)
    log(f"[dry-run] الشهر={month} من {start} إلى {end}")
    for sector in sectors:
        items = client.search(list(sector.bbox), start, end)
        triaged = triage_items(items, sector, state.rejected(sector.id))
        ok = [t for t in triaged if t.ok]
        chosen = select_monthly_scenes([t.item for t in ok], sector)
        log(f"[dry-run] {sector.id}: مشاهد الشهر={len(items)} "
            f"اجتاز الفرز={len(ok)} سيُختار للمركّب={len(chosen)}")
        for t in triaged[:5]:
            props = t.item["properties"]
            log(f"    {t.id} {props.get('datetime')} "
                f"cloud={props.get('eo:cloud_cover')} "
                f"{'OK' if t.ok else t.reason}")
    log("[dry-run] لم يُحمَّل أي بكسل ولم تُكتب أي بيانات.")
    return 0


def parse_args(argv: Optional[list[str]] = None) -> RunConfig:
    parser = argparse.ArgumentParser(
        description="تحديث بيانات خط شاطئ الساحل المصري من Sentinel-2")
    parser.add_argument("--mode", default="weekly",
                        choices=["weekly", "current-month", "latest",
                                 "backfill", "month", "all"],
                        help="weekly: شهر حالي + latest + استكمال أرشيف "
                             "محدود؛ month: شهر معين بـ --month")
    parser.add_argument("--sector", action="append", dest="sectors",
                        help="معرّف قطاع (قابل للتكرار)؛ الافتراضي الكل")
    parser.add_argument("--month",
                        help="شهر YYYY-MM (مثال 2026-01) لوضع month")
    parser.add_argument("--max-backfill-sector-months", type=int, default=7,
                        help="حد آمن لاستكمال الأرشيف لكل تشغيل (افتراضي 7)")
    parser.add_argument("--time-budget-min", type=float, default=240.0,
                        help="ميزانية وقت التشغيل بالدقائق")
    parser.add_argument("--resolution", type=int, default=RESOLUTION_M,
                        help="دقة الشبكة بالمتر (افتراضي 10)")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--checkpoint-dir", type=Path,
                        default=DEFAULT_CHECKPOINT_DIR)
    parser.add_argument("--resume", action="store_true",
                        help="تخطي القطاعات المنجزة في checkpoint اليوم")
    parser.add_argument("--force", action="store_true",
                        help="محجوز لإعادة حساب قسرية مستقبلًا")
    parser.add_argument("--dry-run", action="store_true",
                        help="فحص STAC وفرز فقط، بلا تحميل أو كتابة")
    args = parser.parse_args(argv)
    if args.sectors:
        unknown = [s for s in args.sectors if s not in SECTORS_BY_ID]
        if unknown:
            parser.error(f"قطاعات غير معروفة: {unknown}\n"
                         f"المتاح: {sorted(SECTORS_BY_ID)}")
    if args.mode == "month":
        try:
            validate_month_choice(args.month, cairo_today())
        except ValueError as exc:
            parser.error(str(exc))
    elif args.month and args.mode != "current-month":
        parser.error("--month يُستخدم مع --mode month فقط")
    return RunConfig(
        mode=args.mode, sector_ids=args.sectors, month=args.month,
        max_backfill_sector_months=args.max_backfill_sector_months,
        time_budget_min=args.time_budget_min, resolution=args.resolution,
        data_dir=args.data_dir, checkpoint_dir=args.checkpoint_dir,
        resume=args.resume, force=args.force, dry_run=args.dry_run)


def main(argv: Optional[list[str]] = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
