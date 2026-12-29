# خط شاطئ الساحل المصري — السلوم إلى رفح

موقع ثابت (GitHub Pages) يعرض خط الشاطئ المستخرج من صور Sentinel-2
للساحل المصري على البحر المتوسط، مقسمًا إلى 14 قطاعًا، مع مركّبات
شهرية لآخر 12 شهرًا، وأحدث خط من مشهد واحد صالح، ومقاطع تغيّر
(NSM) بين الشهر الحالي والشهر السابق.

هذا الملف هو توثيق المنهجية والبيانات والتشغيل. الموقع نفسه لا يعرض
منهجية؛ يعرض الخريطة والبيانات فقط.

## بنية المستودع

```
index.html / styles.css / app.js   واجهة الموقع (جذر المستودع)
data/
  index.json                       فهرس: القطاعات والشهور وروابط الملفات
  months/YYYY-MM.json              مركّب شهري لكل قطاع (آخر 12 شهرًا)
  latest.json                      أحدث مشهد صالح لكل قطاع + cascade
  transects/YYYY-MM__YYYY-MM.json مقاطع NSM: الحالي مقابل السابق
  state.json                       ذاكرة pipeline (مشاهد مرفوضة/آخر مشهد)
scripts/update_data.py             pipeline التحديث (محلي وActions)
tests/test_update_data.py          اختبارات وحدات دون شبكة
.github/workflows/update-data.yml  تحديث أسبوعي + commit عند التغير
.github/workflows/pages.yml        نشر GitHub Pages
requirements.txt
```

لا تُحفظ أي صور خام في المستودع؛ البيانات المنشورة خطوط مضغوطة فقط.

## المنهجية

المصدر الوحيد للصور: **Sentinel-2 L2A** من كتالوج Planetary Computer
STAC العام (`sentinel-2-l2a`)، دون حساب ودون مفاتيح. لا تُستخدم
Landsat ولا Sentinel-1 SAR.

لكل قطاع خط مرجعي مفصل على الساحل (غربًا إلى شرقًا، البحر شمالًا)
يُعرَّف في `scripts/update_data.py` (`_REFERENCE_POINTS`، مشتق من خطوط
Composite ديسمبر 2026 المنشورة ومبسط ~400م)، وحوله **شريط ساحلي**
بعرض ±2000م. كل التحليل داخل الشريط فقط؛ لا استخراج عميقًا داخل
اليابسة أو البحر. الخط المرجعي أداة تحديد وقياس، وليس خط شاطئ
منشورًا. (خط anchor/mid التقريبي السابق كان يبعد كيلومترات عن
الشاطئ الفعلي فخرج الشاطئ من الشريط وفشلت بوابة الجودة.)

خطوات الاستخراج:

1. **فرز رخيص (triage) قبل أي تحميل** من بيانات STAC الوصفية:
   نسبة سحب المشهد < 60%، وجود أصول B03/B08/SCL، تغطية بصمة المشهد
   لما لا يقل عن 10% من طول الخط المرجعي (بصمة STAC هي شريط
   التصوير الفعلي لا حدود البلاطة)، واستبعاد المشاهد المسجلة سابقًا
   كمرفوضة في `data/state.json`.
2. قراءة نافذة الشريط فقط من ملفات COG (طلبات HTTP جزئية) على شبكة
   UTM ثابتة للقطاع بدقة 10م، مع تطبيق scale/offset الانعكاس من
   بيانات STAC.
3. **NDWI = (B03 − B08) / (B03 + B08)** بعتبة مشتركة ثابتة
   **NDWI ≥ 0 يعني ماء**، لكل القطاعات والشهور، حتى تبقى المقارنة
   عبر الزمن عادلة. لا عتبة تلقائية لكل مشهد.
4. **حجب SCL**: الصالح فقط أصناف 4 (نبات) و5 (تربة/صخر) و6 (ماء)؛
   تُستبعد السحب وظلها والسيرس والثلج والمشبّع وغير المصنّف، مع
   توسيع قناع السحب بمقدار بكسلين.
5. **تنظيف المكوّنات**: يُحتفظ بأكبر مكوّن مائي في جهة البحر فقط
   (البحر المفتوح)، فيُحذف ماء البحيرات الداخلية (البرلس، البردويل،
   إدكو…) والضفاف والجزر المنفصلة. خط الشاطئ هو حدّ هذا المكوّن
   داخل الشريط، بعد حذف مقاطع أقصر من 300م وتبسيط/تنعيم خفيف.
6. **بوابة جودة** لكل قطاع (انظر أدناه)؛ النتيجة `invalid` لا تُنشر
   كخط، وتُوثَّق فجواتها وسببها.

### المركّب الشهري والأرشيف

- أسبوعيًا يُعاد حساب **مركّب الشهر الحالي فقط** (من أول الشهر حتى
  اليوم، بتوقيت القاهرة) كوسيط per-pixel لقيم NDWI المقنّعة عبر
  مشاهد الشهر المختارة (حتى 16 مشهدًا/بلاطة للقطاع، بأولوية سحب
  أقل وتغطية أعلى وتنويع تواريخ). يُعلَّم `complete: false` حتى
  ينتهي الشهر.
- عند تغيّر الشهر يصبح ملف الشهر السابق أرشيفًا تلقائيًا ويبدأ شهر
  جديد. الشهر السابق يُعدّ نهائيًا إن اكتمل، أو إن غطّى حتى آخر
  7 أيام منه وكل قطاعاته موجودة (`complete: false, final: true`)،
  فلا يُعاد حساب 14 قطاعًا من أجل أيام قليلة.
- يُحتفظ بآخر **12 شهرًا** فقط؛ الأقدم يُحذف.
- ملاحظة تنفيذية: المركّب الشهري هنا يختار حتى 16 مشهدًا/بلاطة
  للقطاع بأولوية الجودة، بينما البيانات الأولية الحالية استخدمت كل
  مشاهد الشهر تقريبًا (حتى 60 بلاطة لقطاع واحد)؛ و`latest` يدمج
  بلاطات المرور الواحد. أول تشغيل أسبوعي سيعيد حساب الشهر الحالي
  بهذا الاختيار الأضيق، فراجع النتيجة قبل اعتمادها إن كان عدد
  المشاهد الأكبر مطلوبًا منهجيًا.
- الشهور الناقصة في الأرشيف تُستكمل **تدريجيًا** بحد آمن لكل تشغيل
  (افتراضيًا 7 قطاع-شهر، الشهر السابق أولًا ثم الأحدث)، ولا يُعاد
  حساب شهر نهائي. عند أول تشغيل على أرشيف فارغ سيستغرق استكمال
  12 شهرًا عدة أسابيع بالإعداد الافتراضي؛ يمكن تسريعه بتشغيل يدوي
  `backfill` بحد أعلى وميزانية وقت أكبر.
- شهر معين للتجربة أو الاستكمال الفوري: وضع `month` مع
  `--month YYYY-MM` (مثال `2026-01`) يحسب مركّب ذلك الشهر بنفس
  المنهجية وبوابة الجودة، لقطاع واحد بـ `--sector` أو لكل القطاعات
  دونها، ويكتب `data/months/YYYY-MM.json` ويحدّث `data/index.json`
  ومقاطع NSM المرتبطة (الشهر مقابل سابقه، والتالي مقابله، والحالي
  مقابل المختار) دون تشغيل `latest` أو `backfill` ودون مساس ببيانات
  شهور أخرى. الشهر يجب أن يكون داخل أرشيف آخر 12 شهرًا وغير
  مستقبلي، وإلا رُفض قبل أي تحميل.

### أحدث مشهد صالح وcascade ملء الفجوات

لكل قطاع يُبحث عن مشاهد أحدث من آخر مشهد منشور. لا يُحدَّث
`latest.json` إلا عند ظهور **مشهد جديد يجتاز بوابة الجودة**
(تغطية بكسلات صالحة ≥ 60% من الشريط وتغطية خط مرجعي ≥ 50%).
المشاهد الفاشلة تُسجَّل في `data/state.json` بسبب الرفض فلا تُفحص
من جديد، وبحد أقصى 3 محاولات تحميل للقطاع في التشغيل الواحد.

إن بقيت فجوات في خط المشهد الأساسي تُملأ بالترتيب:

1. `latest_valid` — المشهد الأساسي نفسه.
2. `adjacent_scene` — مشهد مجاور زمنيًا (±12 يومًا)، تُؤخذ منه
   الأجزاء المقابلة للفجوات فقط.
3. `short_composite` — مركّب وسيط قصير 7 ثم 14 ثم 30 يومًا منتهٍ
   بتاريخ المشهد الأساسي، للأجزاء الناقصة فقط.
4. `monthly_composite` — ما لا بكسل صالح له يُملأ من مركّب الشهر
   الحالي، ويُعلَّم `includedInStats: false`
   (وردي متقطع في الواجهة) ولا يدخل
   أي إحصاء أو مقاطع NSM.
5. ما تبقى **فجوة موثقة** بطولها وسببها وأقرب إحداثي لها، ولا
   تُملأ صامتًا.

### مقاطع NSM

كل 200م على طول الخط المرجعي، مقطع عمودي ±900م يقارن خط الشهر
الحالي بخط الشهر السابق (المقاطع المستبعدة من الإحصاء لا تدخل).
القيمة الأخيرة في كل مقطع هي NSM بالمتر: **الموجب تقدّم نحو البحر
(ترسيب)، السالب تراجع نحو اليابسة (نحر)**. ملخص كل قطاع في ملف
الشهر الحالي (`nsm`: وسيط وIQR وEPR سنوي وعدد المقاطع) يُقرأ مقابل
عدم يقين الشهرين؛ قيم أصغر منه لا تُقرأ كنحر أو ترسيب مؤكد.

### الجودة وعدم اليقين — حدود صريحة

حالة القطاع:

| الحالة | الشروط |
|---|---|
| `valid` | تغطية بكسلات ≥ 85%، تغطية مرجعي ≥ 75%، نسبة طول الخط 0.75–1.35 |
| `warning` | تغطية بكسلات ≥ 60% وتغطية مرجعي ≥ 50% |
| `invalid` | غير ذلك؛ لا خط منشور، فجوات موثقة |

عدم اليقين الأفقي التقريبي بالمتر:

```
u = sqrt((0.5×الدقة)² + حساسية_العتبة² + (15×(1−تغطية_المرجعي))²
         + (5/√وسيط_المشاهدات)²)
```

محصورًا بين 8 و30م، وحالة `warning` لا تقل عن 15م. حساسية العتبة
تُقاس فعليًا بإعادة الاستخراج عند عتبة ±0.05 وقياس وسيط إزاحة
الخط. هذا التقدير **لا يشمل** أثر المد والموج ولحظة التصوير، ولا
عكارة المصبات (رشيد ودمياط وبورسعيد) التي قد تزيح خط NDWI، ولا
خطأ الخط المرجعي التقريبي. تغيّرات شهرية أصغر من عدم اليقين
المدمج (غالبًا ±15–25م) ليست دليل نحر أو ترسيب.

## صيغة البيانات (schema)

البنية هي نفسها التي تقرأها الواجهة حاليًا؛ الـ pipeline يكتبها كما
هي دون تغيير أسماء الحقول. كل الخطوط مرمّزة **`delta-int-1e5`**
كمصفوفة أعداد صحيحة مباشرة:

```json
[lon0×1e5, lat0×1e5, Δlon1, Δlat1, Δlon2, Δlat2, ...]
```

فك الترميز: مجموع تراكمي للأزواج ثم قسمة على 100000، فينتج
`[lon, lat]` بالدرجات. دقة الترميز ~1م.

### `data/index.json`

`title, generatedAt, currentMonth, months[], latest, transects,
sectors[], coverage, settings, coordinateEncoding` حيث:

- `months[]`: `{id, labelAr, start, end, complete, file}` الأحدث أولًا.
- `latest`: `{file, sectors{<id>: {date, status, sceneCount,
  cloudShadowPct, validCoveragePct, gapCount, unfilledGapLengthM,
  uncertaintyM}}}` ملخص فقط؛ التفاصيل في `latest.json`.
- `transects`: `{"YYYY-MM__YYYY-MM": "data/transects/YYYY-MM__YYYY-MM.json"}`
  لكل ملفات المقاطع الموجودة داخل الأرشيف (الحالي مقابل السابق،
  والحالي مقابل شهر مختار يدويًا إن حُسب).
- `sectors[]`: `{anchor, bbox, id, km, mid, name}` بترتيب الساحل
  غربًا إلى شرقًا (فهرس القطاع في ملف المقاطع هو موضعه هنا).
- `coverage`: عدّ حالات قطاعات الشهر الحالي
  `{invalid, missing, total, valid, warning}`.
- `settings`: `{indexType: "ndwi", smoothing: false}`،
  و`coordinateEncoding: "delta-int-1e5"`.

### `data/months/YYYY-MM.json`

`{id, labelAr, start, end, complete, sectors{<id>: {...}}}` ومدخل
القطاع:

- `lines`: مصفوفات delta-int-1e5 لخط المركّب الشهري.
- `gaps`: فجوات موثقة (انظر أدناه)، و`filledSegments: []` دائمًا
  في ملفات الشهور.
- `meta`: `{date, periodStart, periodEnd, periodLabelAr,
  sourceType: "monthly_composite", indexType, threshold, sceneCount,
  sceneDates, sceneIds, sceneCloudCover, passCount,
  validCoveragePct, cloudShadowPct, coverageRatio, lineLengthKm,
  medianValidObs, minValidObs, pctAtLeastMinObs, uncertaintyM,
  gatePass, qualityReasonsAr, geometryQa{farInlandM, farOffshoreM,
  fragmentCount, lengthRatio, pass, reasonsAr,
  removedOffshoreComponents, warning}, gapCount, gapLengthM,
  unfilledGapLengthM}`.
- `status` (`valid|warning|invalid`)، `statusReasonsAr`،
  `uncertaintyM`، `thresholdSensitivityM` (إزاحة وسيطة عند عتبة
  ±0.05)، و`nsm` ملخص المقاطع مقابل الشهر السابق
  `{daysBetween, eprMPerYear, iqrM, medianM, transects}` أو `null`.

### `data/latest.json`

`{id: "latest", labelAr, sectors{<id>: {...}}}` ومدخل القطاع:
`lines` (خط المشهد الأساسي فقط)، `gaps`، `filledSegments` (أجزاء
cascade المكمّلة)، `meta` كما أعلاه مع
`sourceType: "single_scene"` وفترة `null`، `status`،
`statusReasonsAr`، `substitutionsAr`، `checkOutcomeAr`،
`computedAt`، `lastCheckedAt`، `lastCheckedSceneIds`،
`lastRejectedDate`، `lastRejectedSceneIds`، `uncertaintyM`،
`thresholdSensitivityM`.

جزء مكمّل: `{gapId, sourceType, date, periodStart, periodEnd,
sceneDates, sceneIds, validObs, confidence, includedInStats,
lengthM, line}` حيث `sourceType` واحد من `adjacent_scene |
short_composite | monthly_composite`، والأخير وحده
`includedInStats: false` ويُرسم ورديًا متقطعًا.

فجوة: `{id, lengthM, cause, reasonAr, cloudPct, nearThresholdPct,
filled, fillDate, fillPeriodStart, fillPeriodEnd, fillSceneDates,
fillSceneIds, fillValidObs, fillConfidence, fillIncludedInStats,
startChainM, endChainM, line}` حيث `line` قطعة الخط المرجعي
المقابلة للفجوة، و`start/endChainM` موضعها على طول القطاع.

### `data/transects/YYYY-MM__YYYY-MM.json`

`{currentMonth, comparisonMonth, spacingM: 200, transects: [...]}`.
كل مقطع مصفوفة من 7 عناصر:

```
[sectorIndex, chainM, lonCur×1e5, latCur×1e5, lonPrev×1e5, latPrev×1e5, nsmM]
```

نقطتا تقاطع المقطع العمودي مع خطي الشهرين (إحداثيات مطلقة مضروبة
في 1e5، لا delta)، و`nsmM` بالمتر موجبًا نحو البحر.

### `data/state.json`

ذاكرة pipeline فقط (لا تعرضه الواجهة): لكل قطاع
`last_latest_scene_id/datetime` و`rejected{scene_id:{reason,at}}`
(آخر 500) و`last_checked_scene_ids` و`pending` عند تأجيل قطاع
لانتهاء ميزانية الوقت. ملفات checkpoint لكل قطاع تُكتب في
`.checkpoints/` أثناء التشغيل للاستئناف بـ `--resume`، وهي
مستثناة من Git.

## القطاعات الأربعة عشر

| id | القطاع |
|---|---|
| `sallum-barrani` | السلوم – سيدي براني |
| `barrani-negila` | سيدي براني – النجيلة |
| `negila-matrouh` | النجيلة – مرسى مطروح |
| `matrouh-rashekma` | مرسى مطروح – رأس الحكمة |
| `rashekma-alamein` | رأس الحكمة – العلمين |
| `alamein-borg` | العلمين – برج العرب |
| `borg-alex` | برج العرب – الإسكندرية |
| `alex-rashid` | الإسكندرية – رشيد |
| `rashid-burullus` | رشيد – البرلس |
| `burullus-damietta` | البرلس – جمصة – دمياط |
| `damietta-portsaid` | دمياط / رأس البر – بورسعيد |
| `portsaid-bardawil` | بورسعيد – بحيرة البردويل |
| `bardawil-arish` | البردويل – العريش |
| `arish-rafah` | العريش – رفح |

تعريفات القطاعات (anchor/mid/bbox/km) في `scripts/update_data.py`
مطابقة لما في `data/index.json`، والخط المرجعي المفصل لكل قطاع في
`_REFERENCE_POINTS` بالملف نفسه.

## التشغيل المحلي

يتطلب Python 3.12 (يعمل غالبًا على 3.11+).

```bash
python -m venv .venv && source .venv/bin/activate   # ويندوز: .venv\Scripts\activate
pip install -r requirements.txt

# فحص STAC خفيف: بحث وفرز بيانات وصفية فقط، بلا تحميل وبلا كتابة
python scripts/update_data.py --dry-run --sector burullus-damietta

# اختبارات الوحدات (دون شبكة)
python -m unittest discover -s tests -v

# تحديث أسبوعي كامل (شهر حالي + latest + استكمال أرشيف محدود)
python scripts/update_data.py --mode weekly

# قطاع واحد / وضع واحد
python scripts/update_data.py --mode current-month --sector rashid-burullus
python scripts/update_data.py --mode latest --sector arish-rafah
python scripts/update_data.py --mode backfill --max-backfill-sector-months 14

# شهر معين للتجربة: قطاع واحد أو الكل دون --sector
python scripts/update_data.py --mode month --month 2026-01 --sector burullus-damietta
python scripts/update_data.py --mode month --month 2026-01 --dry-run --sector burullus-damietta

# استئناف بعد انقطاع (يتخطى قطاعات checkpoint اليوم نفسه)
python scripts/update_data.py --mode weekly --resume
```

خيارات مهمة: `--time-budget-min` (افتراضي 240؛ عند انتهائها تُؤجَّل
القطاعات المتبقية وتُسجَّل `pending` بدل فشل التشغيل)،
`--resolution` (افتراضي 10م)، `--data-dir`، `--checkpoint-dir`.
التشغيل الكامل ثقيل شبكيًا وحسابيًا (قراءة نوافذ COG لعشرات
المشاهد)؛ مكانه الطبيعي GitHub Actions، والمحلي للفحص وقطاع واحد.

معاينة الموقع محليًا: `python -m http.server` من جذر المستودع ثم
فتح `http://localhost:8000` (فتح `index.html` مباشرة قد يمنع
تحميل JSON بسبب قيود المتصفح).

## GitHub Actions وPages

إعداد مرة واحدة:

1. ارفع المستودع إلى GitHub بفرع رئيسي اسمه `main`.
2. **Settings → Pages → Build and deployment → Source:
   «GitHub Actions»**.
3. **Settings → Actions → General → Workflow permissions:
   «Read and write permissions»** (حتى يستطيع تحديث البيانات عمل
   commit؛ الـ workflow نفسه يطلب `contents: write` صراحة).

التشغيل:

- `update-data.yml`: كل اثنين 03:17 UTC، ويدويًا من تبويب Actions
  مع خيارات الوضع والشهر (`YYYY-MM` لوضع `month`) والقطاع وحد
  الأرشيف وميزانية الوقت. صلاحية
  `contents: write`، و`concurrency` يمنع تداخل تشغيلين دون إلغاء
  الجاري. **commit فقط إن تغيّرت `data/` فعلًا**؛ الكتابة نفسها
  تتجاهل تغيّر الطوابع الزمنية وحده، فلا commit أسبوعي فارغ.
- `pages.yml`: نشر رسمي بـ `upload-pages-artifact` +
  `deploy-pages` من جذر المستودع (الواجهة + `data/`، دون
  scripts/tests). يعمل عند push يدوي على `main` يمس الواجهة،
  ويدويًا، وكـ reusable workflow.

**لماذا لا يتعارض النشر مع commit البيانات؟** الـ commit الذي يعمله
`GITHUB_TOKEN` لا يُطلق workflows أخرى (قاعدة GitHub لمنع التكرار)،
فلو اعتمد النشر على push لفاته تحديث البيانات. لذلك يستدعي
`update-data.yml` ملف `pages.yml` مباشرة بعد الـ commit إن تغيّرت
البيانات، و`pages.yml` نفسه يتجاهل pushات `data/**` و`scripts/**`
حتى لا يتكرر النشر. مجموعة `concurrency: pages` تمنع نشرين
متزامنين.

## التحقق

- `python -m py_compile scripts/update_data.py`
- `python -m unittest discover -s tests -v` — ترميز delta-int-1e5،
  تخطيط الشهور/الأرشيف/التقليم، فرز المشاهد، استخراج اصطناعي
  (حذف بحيرة داخلية)، إشارة NSM. اختبارات الاستخراج تُتخطى إن
  غابت المكتبات الجغرافية.
- `--dry-run` لقطاع واحد يتحقق من وصول STAC والفرز دون تحميل.
- بعد أول تشغيل حقيقي: راجع بصريًا خط قطاع مصب عكر (رشيد) وقطاع
  بحيرة (البرلس/البردويل) مقابل صورة قمر، وراجع `quality` و`gaps`
  و`provenance` في ملف الشهر قبل اعتبار الأرقام نهائية.

## الإسناد والترخيص

يحتوي بيانات Copernicus Sentinel-2 معدّلة، عولجت عبر Microsoft
Planetary Computer. راجع شروط استخدام بيانات Copernicus عند إعادة
النشر.

---

## English summary

Static GitHub Pages site mapping the Mediterranean shoreline of Egypt
(Sallum–Rafah) in 14 sectors, extracted from **Sentinel-2 L2A only**
via the public Planetary Computer STAC catalogue (no Landsat/SAR, no
account or keys). NDWI = (B03−B08)/(B03+B08) with one fixed shared
threshold (≥ 0 = water), SCL masking (valid classes 4/5/6, cloud
dilated), analysis restricted to a ±2000 m coastal strip around an
approximate reference line per sector, and only the main open-sea
component kept (inland lagoons and offshore fragments removed).

Weekly, `scripts/update_data.py` recomputes the **current month's**
per-pixel median composite, updates each sector's **latest valid
single scene** only when a new scene passes the quality gate
(gap-filling cascade: adjacent scene → 7/14/30-day short composite →
current-month composite fill marked
`includedInStats: false` and drawn pink dashed → documented gap), backfills missing archive months
gradually (default cap 7 sector-months per run, never recomputing a
final month), keeps the last **12 months**, and emits NSM transects
every 200 m (current vs previous month; positive = seaward/
accretion). Cheap STAC-metadata triage precedes any download;
rejected scene IDs are remembered in `data/state.json`; per-sector
checkpoints in `.checkpoints/` (not committed) allow `--resume`.

Data are compact JSON in the exact schema the frontend already
reads, with `delta-int-1e5` coordinate encoding (flat arrays
`[lon0×1e5, lat0×1e5, Δlon, Δlat, …]`, cumulative sum ÷ 1e5):
`data/index.json`, `data/months/YYYY-MM.json`, `data/latest.json`,
`data/transects/YYYY-MM__YYYY-MM.json` (full schema above, in
Arabic). Each sector entry carries status (`valid`/`warning`/
`invalid`), quality metrics, an uncertainty estimate in metres
(pixel + measured threshold sensitivity + coverage + observation
count, clamped 8–30 m, `warning` ≥ 15 m; tide/wave and turbid-mouth
effects excluded), documented gaps, and provenance (scene IDs/dates).
Monthly changes smaller than the combined uncertainty are not
evidence of erosion or accretion.

Automation: `update-data.yml` runs Mondays 03:17 UTC plus manual
dispatch, `contents: write`, concurrency-guarded, committing only
when `data/` actually changes (timestamp-only rewrites are
suppressed). Because pushes made with `GITHUB_TOKEN` do not trigger
other workflows, it then calls `pages.yml` directly as a reusable
workflow when data changed; `pages.yml` (official
`upload-pages-artifact`/`deploy-pages`, site staged from repo root)
also runs on manual pushes touching the frontend and ignores
`data/**` pushes, so deployment never conflicts with or misses a
data commit. One-time setup: default branch `main`, Settings →
Pages → Source: **GitHub Actions**, Actions workflow permissions:
read/write.

Local use: `pip install -r requirements.txt`, then
`python scripts/update_data.py --dry-run --sector burullus-damietta`
(metadata-only STAC check), `python -m unittest discover -s tests`,
or `--mode weekly|current-month|latest|backfill` (full runs are
heavy; Actions is their natural home). Contains modified Copernicus
Sentinel-2 data processed via Microsoft Planetary Computer.
