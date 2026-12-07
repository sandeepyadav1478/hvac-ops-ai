"""Fixed, pre-approved customer messages. Used wherever wording must be exact (safety, requested
times, dispatcher confirmations) or when the AI is unavailable or its reply failed a check.
Limit: en/ar/hi/ur only; other languages fall back to English. Native speakers should review
these, and more languages can be added as real traffic shows them.
"""
import re

EMERGENCY_LINE = "+971 4 000 0000"  # fictitious, from service_policy.md

T = {
    "en": {
        "requested_time": "I have noted your requested time ({t}) and passed it to our dispatcher. It is not confirmed yet; the dispatcher will contact you to agree the visit time.",
        "safety": f"For your safety: only if it is safe to do so, switch the equipment off at the isolator, keep people away, and call our emergency line {EMERGENCY_LINE}.",
        "emergency_line": f"As this is urgent, you can also call our emergency line {EMERGENCY_LINE}.",
        "out_of_hours": "Our dispatch desk is open Monday to Friday, 08:00-17:00 (Dubai time). The team will respond when the desk opens.",
        "logged": "Thank you. Your request has been logged and our service team will contact you to confirm the next steps.",
        "ask_details": "Thank you. To log this, please send your name and company, the site address, the machine's serial number (or a photo of its nameplate) and what is wrong.",
        "fallback": "Thank you, we have received your message. A member of our service team will review it and contact you.",
        "unclear_voice": "Sorry, we could not understand your voice note. Could you please send it again or type the problem?",
        "confirm": "Your service visit is confirmed for {time}. Ticket {id}. Reply here if you need to change it.",
    },
    "ar": {
        "requested_time": "سجّلنا الوقت الذي طلبته ({t}) وأرسلناه إلى مسؤول الجدولة. لم يتم تأكيده بعد، وسيتواصل معك لتحديد موعد الزيارة.",
        "safety": f"من أجل سلامتك: فقط إذا كان ذلك آمنًا، أطفئ الجهاز من مفتاح العزل، وأبعد الأشخاص عنه، واتصل بخط الطوارئ {EMERGENCY_LINE}.",
        "emergency_line": f"بما أن الحالة طارئة، يمكنك أيضًا الاتصال بخط الطوارئ {EMERGENCY_LINE}.",
        "out_of_hours": "مكتب الجدولة يعمل من الاثنين إلى الجمعة، من 08:00 إلى 17:00 (بتوقيت دبي). سيرد عليك الفريق عند فتح المكتب.",
        "logged": "شكرًا لك. تم تسجيل طلبك، وسيتواصل معك فريق الخدمة لتأكيد الخطوات التالية.",
        "ask_details": "شكرًا لك. لتسجيل الطلب، أرسل لنا من فضلك اسمك واسم الشركة، وعنوان الموقع، والرقم التسلسلي للجهاز (أو صورة للوحة البيانات)، وما هي المشكلة.",
        "fallback": "شكرًا لك، استلمنا رسالتك. سيراجعها أحد أعضاء فريق الخدمة ويتواصل معك.",
        "unclear_voice": "عذرًا، لم نتمكن من فهم الرسالة الصوتية. هل يمكنك إرسالها مرة أخرى أو كتابة المشكلة؟",
        "confirm": "تم تأكيد زيارة الخدمة في {time}. رقم الطلب {id}. راسلنا هنا إذا أردت تغيير الموعد.",
    },
    "hi": {
        "requested_time": "आपने जो समय माँगा है ({t}), वह हमने नोट करके डिस्पैचर को भेज दिया है। यह अभी पक्का नहीं है; डिस्पैचर आपसे संपर्क करके विज़िट का समय तय करेंगे।",
        "safety": f"आपकी सुरक्षा के लिए: सिर्फ़ अगर ऐसा करना सुरक्षित हो, तो मशीन को आइसोलेटर से बंद कर दें, लोगों को दूर रखें, और हमारी इमरजेंसी लाइन {EMERGENCY_LINE} पर कॉल करें।",
        "emergency_line": f"यह अर्जेंट है, इसलिए आप हमारी इमरजेंसी लाइन {EMERGENCY_LINE} पर भी कॉल कर सकते हैं।",
        "out_of_hours": "हमारा डिस्पैच डेस्क सोमवार से शुक्रवार, 08:00-17:00 (दुबई समय) खुला रहता है। डेस्क खुलने पर टीम आपको जवाब देगी।",
        "logged": "धन्यवाद। आपकी रिक्वेस्ट दर्ज कर ली गई है, और हमारी सर्विस टीम अगले कदम तय करने के लिए आपसे संपर्क करेगी।",
        "ask_details": "धन्यवाद। रिक्वेस्ट दर्ज करने के लिए कृपया अपना नाम और कंपनी, साइट का पता, मशीन का सीरियल नंबर (या नेमप्लेट की फ़ोटो) और समस्या क्या है, भेजें।",
        "fallback": "धन्यवाद, हमें आपका संदेश मिल गया है। हमारी सर्विस टीम का कोई सदस्य इसे देखकर आपसे संपर्क करेगा।",
        "unclear_voice": "माफ़ कीजिए, हम आपका वॉइस नोट समझ नहीं पाए। क्या आप इसे दोबारा भेज सकते हैं या समस्या लिखकर बता सकते हैं?",
        "confirm": "आपकी सर्विस विज़िट {time} के लिए पक्की हो गई है। टिकट {id}। बदलाव के लिए यहीं जवाब दें।",
    },
    "ur": {
        "requested_time": "آپ نے جو وقت مانگا ہے ({t}) وہ ہم نے نوٹ کر کے ڈسپیچر کو بھیج دیا ہے۔ یہ ابھی طے نہیں ہوا؛ ڈسپیچر آپ سے رابطہ کر کے وزٹ کا وقت طے کریں گے۔",
        "safety": f"آپ کی حفاظت کے لیے: صرف اگر ایسا کرنا محفوظ ہو تو مشین کو آئسولیٹر سے بند کر دیں، لوگوں کو دور رکھیں، اور ہماری ایمرجنسی لائن {EMERGENCY_LINE} پر کال کریں۔",
        "emergency_line": f"چونکہ یہ ہنگامی معاملہ ہے، آپ ہماری ایمرجنسی لائن {EMERGENCY_LINE} پر بھی کال کر سکتے ہیں۔",
        "out_of_hours": "ہمارا ڈسپیچ ڈیسک پیر سے جمعہ، 08:00 سے 17:00 (دبئی وقت) تک کھلا رہتا ہے۔ ڈیسک کھلنے پر ٹیم آپ کو جواب دے گی۔",
        "logged": "شکریہ۔ آپ کی درخواست درج کر لی گئی ہے، اور ہماری سروس ٹیم اگلے مراحل طے کرنے کے لیے آپ سے رابطہ کرے گی۔",
        "ask_details": "شکریہ۔ درخواست درج کرنے کے لیے براہ کرم اپنا نام اور کمپنی، سائٹ کا پتہ، مشین کا سیریل نمبر (یا نیم پلیٹ کی تصویر) اور مسئلہ کیا ہے، بھیجیں۔",
        "fallback": "شکریہ، ہمیں آپ کا پیغام مل گیا ہے۔ ہماری سروس ٹیم کا کوئی رکن اسے دیکھ کر آپ سے رابطہ کرے گا۔",
        "unclear_voice": "معذرت، ہم آپ کا وائس نوٹ سمجھ نہیں سکے۔ کیا آپ اسے دوبارہ بھیج سکتے ہیں یا مسئلہ لکھ کر بتا سکتے ہیں؟",
        "confirm": "آپ کا سروس وزٹ {time} کے لیے طے ہو گیا ہے۔ ٹکٹ {id}۔ تبدیلی کے لیے یہیں جواب دیں۔",
    },
}


def msg(key: str, lang: str, **kw) -> str:
    return T.get(lang, T["en"])[key].format(**kw)


def guess_language(text: str) -> str | None:
    """Script-based guess, used only when the AI is not available to tell us."""
    if re.search(r"[ऀ-ॿ]", text):
        return "hi"
    if re.search(r"[ٹڈڑںےۓہھ۔]", text):  # letters Urdu uses and Arabic does not
        return "ur"
    if re.search(r"[؀-ۿ]", text):
        return "ar"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return None
