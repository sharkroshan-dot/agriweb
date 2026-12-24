export type AppLanguage = "en" | "ta" | "hi";

type TranslationRow = { ta: string; hi: string };

const uiTranslations: Record<string, TranslationRow> = {
  "Home": { ta: "முகப்பு", hi: "होम" },
  "Marketplace": { ta: "சந்தை", hi: "बाज़ार" },
  "Nearby": { ta: "அருகில்", hi: "आस-पास" },
  "Roadmap": { ta: "வழித்தடம்", hi: "मार्ग योजना" },
  "Dashboard": { ta: "டாஷ்போர்டு", hi: "डैशबोर्ड" },
  "Overview": { ta: "கண்ணோட்டம்", hi: "अवलोकन" },
  "Orders": { ta: "ஆர்டர்கள்", hi: "ऑर्डर" },
  "Products": { ta: "பொருட்கள்", hi: "उत्पाद" },
  "Fulfillment": { ta: "நிறைவேற்றம்", hi: "पूर्ति" },
  "Analytics": { ta: "பகுப்பாய்வு", hi: "विश्लेषण" },
  "Incoming Stock": { ta: "வரும் சரக்கு", hi: "आने वाला स्टॉक" },
  "Packing": { ta: "பேக்கிங்", hi: "पैकिंग" },
  "Dispatch": { ta: "அனுப்புதல்", hi: "डिस्पैच" },
  "Pickup": { ta: "எடுப்பு", hi: "पिकअप" },
  "Deliveries": { ta: "விநியோகங்கள்", hi: "डिलीवरी" },
  "Earnings": { ta: "வருமானம்", hi: "कमाई" },
  "Messages": { ta: "செய்திகள்", hi: "संदेश" },
  "Settings": { ta: "அமைப்புகள்", hi: "सेटिंग्स" },
  "My Profile": { ta: "எனது சுயவிவரம்", hi: "मेरी प्रोफ़ाइल" },
  "Profile": { ta: "சுயவிவரம்", hi: "प्रोफ़ाइल" },
  "Sign out": { ta: "வெளியேறு", hi: "साइन आउट" },
  "Sign Out": { ta: "வெளியேறு", hi: "साइन आउट" },
  "Personal Information": { ta: "தனிப்பட்ட தகவல்", hi: "व्यक्तिगत जानकारी" },
  "Addresses": { ta: "முகவரிகள்", hi: "पते" },
  "My Orders": { ta: "எனது ஆர்டர்கள்", hi: "मेरे ऑर्डर" },
  "Delivery Slots": { ta: "விநியோக நேரங்கள்", hi: "डिलीवरी स्लॉट" },
  "Bulk & Event Orders": { ta: "மொத்த மற்றும் நிகழ்வு ஆர்டர்கள்", hi: "थोक और इवेंट ऑर्डर" },
  "Farm Basket Subscriptions": { ta: "பண்ணைக் கூடை சந்தாக்கள்", hi: "फार्म बास्केट सदस्यताएँ" },
  "Payments & Wallet": { ta: "கட்டணங்கள் மற்றும் வாலெட்", hi: "भुगतान और वॉलेट" },
  "Refunds & Returns": { ta: "பணத்திருப்பம் மற்றும் திருப்பி அனுப்புதல்", hi: "रिफंड और रिटर्न" },
  "Trace a Lot": { ta: "தொகுதியைக் கண்காணி", hi: "लॉट ट्रेस करें" },
  "Shopping & Benefits": { ta: "ஷாப்பிங் மற்றும் நன்மைகள்", hi: "खरीदारी और लाभ" },
  "Orders & Delivery": { ta: "ஆர்டர்கள் மற்றும் விநியோகம்", hi: "ऑर्डर और डिलीवरी" },
  "Discover & Shop": { ta: "கண்டறிந்து வாங்குங்கள்", hi: "खोजें और खरीदें" },
  "Community & Support": { ta: "சமூகம் மற்றும் உதவி", hi: "समुदाय और सहायता" },
  "Products & Inventory": { ta: "பொருட்கள் மற்றும் சரக்கு", hi: "उत्पाद और इन्वेंटरी" },
  "Orders & Fulfillment": { ta: "ஆர்டர்கள் மற்றும் நிறைவேற்றம்", hi: "ऑर्डर और पूर्ति" },
  "Customer Orders": { ta: "வாடிக்கையாளர் ஆர்டர்கள்", hi: "ग्राहक ऑर्डर" },
  "Packing & Checking": { ta: "பேக்கிங் மற்றும் சரிபார்ப்பு", hi: "पैकिंग और जाँच" },
  "Batches & Traceability": { ta: "தொகுதிகள் மற்றும் தடமறிதல்", hi: "बैच और ट्रेसबिलिटी" },
  "Warehouse Returns": { ta: "கிடங்கு திருப்பிகள்", hi: "वेयरहाउस रिटर्न" },
  "B2B & Cooperative": { ta: "B2B மற்றும் கூட்டுறவு", hi: "B2B और सहकारी" },
  "Business RFQs": { ta: "வணிக RFQ கோரிக்கைகள்", hi: "व्यापार RFQ" },
  "Bulk Purchase Requests": { ta: "மொத்த கொள்முதல் கோரிக்கைகள்", hi: "थोक खरीद अनुरोध" },
  "B2B Supply Contracts": { ta: "B2B விநியோக ஒப்பந்தங்கள்", hi: "B2B आपूर्ति अनुबंध" },
  "B2B Fulfillment Orders": { ta: "B2B நிறைவேற்ற ஆர்டர்கள்", hi: "B2B पूर्ति ऑर्डर" },
  "Farmer Cooperative": { ta: "விவசாயிகள் கூட்டுறவு", hi: "किसान सहकारी" },
  "Delivery & Routes": { ta: "விநியோகம் மற்றும் வழித்தடங்கள்", hi: "डिलीवरी और मार्ग" },
  "Order Map": { ta: "ஆர்டர் வரைபடம்", hi: "ऑर्डर मानचित्र" },
  "Smart Route Planner": { ta: "செயல்முறை வழித்தட திட்டமிடல்", hi: "स्मार्ट रूट प्लानर" },
  "My Delivery Route": { ta: "எனது விநியோக வழித்தடம்", hi: "मेरा डिलीवरी मार्ग" },
  "Supply & Delivery Calendar": { ta: "வழங்கல் மற்றும் விநியோக நாட்காட்டி", hi: "आपूर्ति और डिलीवरी कैलेंडर" },
  "Insights & Planning": { ta: "நுண்ணறிவு மற்றும் திட்டமிடல்", hi: "अंतर्दृष्टि और योजना" },
  "Support & Learning": { ta: "ஆதரவு மற்றும் கற்றல்", hi: "सहायता और सीखना" },
  "Earnings & Customers": { ta: "வருமானம் மற்றும் வாடிக்கையாளர்கள்", hi: "कमाई और ग्राहक" },
  "Account & Security": { ta: "கணக்கு மற்றும் பாதுகாப்பு", hi: "खाता और सुरक्षा" },
  "AgriConnect Score": { ta: "AgriConnect மதிப்பெண்", hi: "AgriConnect स्कोर" },
  "Business": { ta: "வணிகம்", hi: "व्यवसाय" },
  "Business Profile": { ta: "வணிக சுயவிவரம்", hi: "व्यापार प्रोफ़ाइल" },
  "Business account": { ta: "வணிகக் கணக்கு", hi: "व्यापार खाता" },
  "Business notifications": { ta: "வணிக அறிவிப்புகள்", hi: "व्यापार सूचनाएँ" },
  "New RFQ activity": { ta: "புதிய RFQ செயல்பாடு", hi: "नई RFQ गतिविधि" },
  "Quote decisions": { ta: "விலைப்புள்ளி முடிவுகள்", hi: "कोटेशन निर्णय" },
  "Order updates": { ta: "ஆர்டர் புதுப்பிப்புகள்", hi: "ऑर्डर अपडेट" },
  "Delivery updates": { ta: "விநியோக புதுப்பிப்புகள்", hi: "डिलीवरी अपडेट" },
  "Payment updates": { ta: "கட்டண புதுப்பிப்புகள்", hi: "भुगतान अपडेट" },
  "Supplier messages": { ta: "வழங்குநர் செய்திகள்", hi: "आपूर्तिकर्ता संदेश" },
  "Communication channels": { ta: "தொடர்பு வழிகள்", hi: "संचार माध्यम" },
  "Email notifications": { ta: "மின்னஞ்சல் அறிவிப்புகள்", hi: "ईमेल सूचनाएँ" },
  "SMS notifications": { ta: "SMS அறிவிப்புகள்", hi: "SMS सूचनाएँ" },
  "Browser push notifications": { ta: "உலாவி புஷ் அறிவிப்புகள்", hi: "ब्राउज़र पुश सूचनाएँ" },
  "Workspace Preferences": { ta: "பணியிடம் விருப்பங்கள்", hi: "कार्यस्थान प्राथमिकताएँ" },
  "Workspace preferences": { ta: "பணியிடம் விருப்பங்கள்", hi: "कार्यस्थान प्राथमिकताएँ" },
  "Choose your language and appearance. Changes apply immediately and are saved to your account.": { ta: "உங்கள் மொழி மற்றும் தோற்றத்தைத் தேர்ந்தெடுக்கவும். மாற்றங்கள் உடனடியாகப் பயன்படுத்தப்பட்டு உங்கள் கணக்கில் சேமிக்கப்படும்.", hi: "अपनी भाषा और रूप चुनें। बदलाव तुरंत लागू होंगे और आपके खाते में सहेजे जाएंगे।" },
  "Language": { ta: "மொழி", hi: "भाषा" },
  "Appearance": { ta: "தோற்றம்", hi: "दिखावट" },
  "System": { ta: "கணினி", hi: "सिस्टम" },
  "Light": { ta: "ஒளி", hi: "हल्का" },
  "Dark": { ta: "இருள்", hi: "गहरा" },
  "English": { ta: "ஆங்கிலம்", hi: "अंग्रेज़ी" },
  "Tamil": { ta: "தமிழ்", hi: "तमिल" },
  "Hindi": { ta: "இந்தி", hi: "हिंदी" },
  "Save": { ta: "சேமி", hi: "सहेजें" },
  "Save Settings": { ta: "அமைப்புகளைச் சேமிக்கவும்", hi: "सेटिंग्स सहेजें" },
  "Save changes": { ta: "மாற்றங்களைச் சேமிக்கவும்", hi: "बदलाव सहेजें" },
  "Reset": { ta: "மீட்டமை", hi: "रीसेट" },
  "Cancel": { ta: "ரத்து செய்", hi: "रद्द करें" },
  "Submit": { ta: "சமர்ப்பிக்கவும்", hi: "जमा करें" },
  "Search": { ta: "தேடு", hi: "खोजें" },
  "Filter": { ta: "வடிகட்டி", hi: "फ़िल्टर" },
  "All": { ta: "அனைத்தும்", hi: "सभी" },
  "Status": { ta: "நிலை", hi: "स्थिति" },
  "Date": { ta: "தேதி", hi: "तारीख" },
  "Name": { ta: "பெயர்", hi: "नाम" },
  "Phone": { ta: "தொலைபேசி", hi: "फ़ोन" },
  "Email": { ta: "மின்னஞ்சல்", hi: "ईमेल" },
  "Address": { ta: "முகவரி", hi: "पता" },
  "Quantity": { ta: "அளவு", hi: "मात्रा" },
  "Price": { ta: "விலை", hi: "कीमत" },
  "Total": { ta: "மொத்தம்", hi: "कुल" },
  "Amount": { ta: "தொகை", hi: "राशि" },
  "Payment": { ta: "கட்டணம்", hi: "भुगतान" },
  "Loading...": { ta: "ஏற்றுகிறது...", hi: "लोड हो रहा है..." },
  "No data found": { ta: "தரவு எதுவும் இல்லை", hi: "कोई डेटा नहीं मिला" },
  "Retry": { ta: "மீண்டும் முயற்சி", hi: "पुनः प्रयास करें" },
  "Notifications": { ta: "அறிவிப்புகள்", hi: "सूचनाएँ" },
  "AI Farm Advisor": { ta: "AI பண்ணை ஆலோசகர்", hi: "AI कृषि सलाहकार" },
  "Voice Assistant": { ta: "குரல் உதவியாளர்", hi: "वॉइस असिस्टेंट" },
  "Education Center": { ta: "கல்வி மையம்", hi: "शिक्षा केंद्र" },
  "Customers": { ta: "வாடிக்கையாளர்கள்", hi: "ग्राहक" },
  "Ratings & Reviews": { ta: "மதிப்பீடுகள் மற்றும் விமர்சனங்கள்", hi: "रेटिंग और समीक्षाएँ" },
  "Offers & Coupons": { ta: "சலுகைகள் மற்றும் கூப்பன்கள்", hi: "ऑफ़र और कूपन" },
  "Create RFQ": { ta: "RFQ உருவாக்கு", hi: "RFQ बनाएँ" },
  "My RFQs": { ta: "எனது RFQ-கள்", hi: "मेरे RFQ" },
  "Supply Contracts": { ta: "வழங்கல் ஒப்பந்தங்கள்", hi: "आपूर्ति अनुबंध" },
  "Orders & Deliveries": { ta: "ஆர்டர்கள் மற்றும் விநியோகங்கள்", hi: "ऑर्डर और डिलीवरी" },
  "Bulk Fulfillment": { ta: "மொத்த நிறைவேற்றம்", hi: "थोक पूर्ति" },
  "Payments": { ta: "கட்டணங்கள்", hi: "भुगतान" },
  "Invoices": { ta: "விலைப்பட்டியல்", hi: "चालान" },
  "My Suppliers": { ta: "எனது வழங்குநர்கள்", hi: "मेरे आपूर्तिकर्ता" },
  "Farm Collection": { ta: "பண்ணை சேகரிப்பு", hi: "फार्म संग्रह" },
  "Pickup Routes": { ta: "எடுப்பு வழித்தடங்கள்", hi: "पिकअप मार्ग" },
  "B2B Pickup & Fulfillment": { ta: "B2B எடுப்பு மற்றும் நிறைவேற்றம்", hi: "B2B पिकअप और पूर्ति" },
  "Order Consolidation": { ta: "ஆர்டர் ஒருங்கிணைப்பு", hi: "ऑर्डर समेकन" },
  "Fulfillment & Dispatch": { ta: "நிறைவேற்றம் மற்றும் அனுப்புதல்", hi: "पूर्ति और डिस्पैच" },
  "Quality Inspection": { ta: "தர ஆய்வு", hi: "गुणवत्ता जाँच" },
  "Cold Storage": { ta: "குளிர்சாதன சேமிப்பு", hi: "कोल्ड स्टोरेज" },
  "Transfers": { ta: "இடமாற்றங்கள்", hi: "स्थानांतरण" },
  "Warehouse Settings": { ta: "கிடங்கு அமைப்புகள்", hi: "वेयरहाउस सेटिंग्स" },
  "Delivery Routes": { ta: "விநியோக வழித்தடங்கள்", hi: "डिलीवरी मार्ग" },
  "My Deliveries": { ta: "எனது விநியோகங்கள்", hi: "मेरी डिलीवरी" },
  "Pickup Assignments": { ta: "எடுப்பு ஒதுக்கீடுகள்", hi: "पिकअप असाइनमेंट" },
  "Working Hours": { ta: "வேலை நேரங்கள்", hi: "कार्य समय" },
  "Admin settings": { ta: "நிர்வாக அமைப்புகள்", hi: "एडमिन सेटिंग्स" },
  "Platform settings": { ta: "தள அமைப்புகள்", hi: "प्लेटफ़ॉर्म सेटिंग्स" },
  "System Settings": { ta: "கணினி அமைப்புகள்", hi: "सिस्टम सेटिंग्स" },
  "Users & Roles": { ta: "பயனர்கள் மற்றும் பங்குகள்", hi: "उपयोगकर्ता और भूमिकाएँ" },
  "Reports": { ta: "அறிக்கைகள்", hi: "रिपोर्ट" },
  "Farmers": { ta: "விவசாயிகள்", hi: "किसान" },
  "Warehouses": { ta: "கிடங்குகள்", hi: "वेयरहाउस" },
  "Delivery Partners": { ta: "விநியோக கூட்டாளர்கள்", hi: "डिलीवरी पार्टनर" },
  "Privacy": { ta: "தனியுரிமை", hi: "गोपनीयता" },
  "Security": { ta: "பாதுகாப்பு", hi: "सुरक्षा" },
  "Account Management": { ta: "கணக்கு மேலாண்மை", hi: "खाता प्रबंधन" },
  "Business Settings": { ta: "வணிக அமைப்புகள்", hi: "व्यापार सेटिंग्स" },
  "Farmer Settings": { ta: "விவசாயி அமைப்புகள்", hi: "किसान सेटिंग्स" },
  "Delivery Partner": { ta: "விநியோக கூட்டாளர்", hi: "डिलीवरी पार्टनर" },
  "Warehouse": { ta: "கிடங்கு", hi: "वेयरहाउस" },
  "Customer": { ta: "வாடிக்கையாளர்", hi: "ग्राहक" },
  "Farmer": { ta: "விவசாயி", hi: "किसान" },
  "Admin": { ta: "நிர்வாகி", hi: "एडमिन" },
};

const reverseMaps: Record<Exclude<AppLanguage, "en">, Map<string, string>> = {
  ta: new Map(Object.entries(uiTranslations).map(([english, row]) => [row.ta, english])),
  hi: new Map(Object.entries(uiTranslations).map(([english, row]) => [row.hi, english])),
};

const escapeRegExp = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const englishKeys = Object.keys(uiTranslations).sort((a, b) => b.length - a.length);

export function translateUiText(input: string, language: AppLanguage): string {
  if (!input || language === "en") {
    if (!input) return input;
  }

  let englishText = input;
  for (const map of Object.values(reverseMaps)) {
    for (const [translated, english] of map.entries()) {
      if (englishText.includes(translated)) {
        englishText = englishText.replace(
          new RegExp(escapeRegExp(translated), "gu"),
          english
        );
      }
    }
  }

  if (language === "en") return englishText;

  let output = englishText;
  for (const english of englishKeys) {
    const translated = uiTranslations[english][language];
    if (!translated || output === translated) continue;
    const pattern = new RegExp(
      `(^|[^\\p{L}\\p{N}])(${escapeRegExp(english)})(?=$|[^\\p{L}\\p{N}])`,
      "giu"
    );
    output = output.replace(pattern, (_match, prefix: string) => `${prefix}${translated}`);
  }
  return output;
}
