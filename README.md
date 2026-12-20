# Random ideas Bots

بوتات قناة [Random ideas | النشرة الذكية](https://t.me/RandomIdeasLiveDz) على تليغرام.

- 🌦️ **الراصد | طقس الجزائر** `@RandomIdeasWeatherBot` — نشرة طقس يومية من Open-Meteo.
- 🤖 **ومضة | تقنية وذكاء اصطناعي** `@WamdaTechDzBot` — أخبار تقنية مختصرة بالعربية مع المصدر.
- ⚽ **الكابتن | رياضة** `@CaptainSportsDzBot` — مواعيد أهم المباريات ونتائجها بتوقيت الجزائر.
- 🪐 **المدار | علوم وفضاء** — مرشحو علوم وفضاء من NASA وESA للمراجعة والتلخيص بالعربية.
- 🧭 **Welly** `@Freemanx17bot` — تنظيم ومراقبة.

## التشغيل

الكود Python بمكتبة قياسية، وPillow وحدها لرسم البطاقات.

```bash
python3 bots.py weather   # طباعة نشرة الطقس دون نشر
python3 bots.py tech      # مرشحو أخبار للمراجعة والتلخيص، لا للنشر المباشر
python3 bots.py sports    # مواعيد المباريات عند توفر مفتاح API-Football
python3 bots.py results   # حصيلة السهرة: مباريات اليوم المنتهية ذات الأولوية
python3 bots.py space     # مرشحو علوم وفضاء للمراجعة، لا للنشر المباشر
```

قسم `tech` يجلب أولًا خلاصات RSS الرسمية في `rss_feeds.json` (OpenAI وClaude
وDeepMind وGoogle AI وMeta Engineering وHugging Face وTechCrunch AI)، ويرتب
المرشحين بنقاط أهمية مع منع تكرار، ولا يلجأ إلى GDELT إلا عند قلة المرشحين.
لا نشر آلي أبدًا لقسم التقنية: الإخراج للمراجعة البشرية والتلخيص بالعربية فقط،
وبطاقة ومضة البنفسجية تُرسم بـPillow بعد اعتماد الخبر.

النشر الفعلي يحتاج توكن البوت في متغير بيئة واسم القناة صراحة:

```bash
WEATHER_BOT_TOKEN=... python3 bots.py weather --send --channel @RandomIdeasLiveDz
```

## الأسرار

التوكنات والمفاتيح لا توجد في هذا المستودع أبدًا. في GitHub Actions تُحفظ في
**Settings ← Secrets and variables ← Actions** بالأسماء:

- `WEATHER_BOT_TOKEN`
- `TECH_BOT_TOKEN`
- `SPORTS_BOT_TOKEN`
- `API_FOOTBALL_KEY`

## المصادر والحدود

- الطقس: Open-Meteo، بلا مفتاح، والخطة المجانية لغير التجاري.
- التقنية: RSS رسمي أولًا وGDELT ثانويًا عند الحاجة، مع منع تكرار وذكر المصدر والوقت، ولا نشر مباشر للعناوين الإنجليزية.
- الرياضة: API-Football، والخطة المجانية 100 طلب يوميًا، لذلك Cache وطلبات قليلة مجدولة.
- المدار: RSS رسمي من NASA وESA Space Science، ترتيب أهمية ومنع تكرار وذكر المصدر والوقت، ولا نشر مباشر قبل اعتماد آلية المراجعة.
- تنبيهات الطقس المنشورة توقعات، لا تحذيرات رسمية.
