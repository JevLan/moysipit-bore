# مويسىپىت بۆرە Telegram Bot (Güncellenmiş)

Mevcut tüm komutların, veritabanı tablolarının, broadcast akışının, quiz/puan sisteminin, moderasyonun ve webhook/polling yapısının korunduğu tek parça bot paketidir.

## Yapılan İyileştirmeler
- **Ayet/Hadis Halüsinasyon Koruması:** Dini sorularda `temperature=0.1` kullanımı, `verified_sources.json` üzerinden basit eşleştirme (RAG) ve kaynak doğrulanmadığında uydurma yasağı.
- **Uygurca Kalite ve Alfabe Kilidi:** `SYSTEM_INSTRUCTION` içinde standart Arap alfabesiyle Uygurca, bağlamsal çeviri ve uyarı notu.
- **Küçük Yazım/İmla Düzeltmeleri:** SQL/mesaj tarafındaki `ساقланды` -> `ساقلاندى` ve `غاۋاپ` -> `جاۋاب` gibi ufak hatalar giderildi.

## Kurulum
```bash
pip install python-telegram-bot[job-queue] google-genai httpx
python bot.py
```
