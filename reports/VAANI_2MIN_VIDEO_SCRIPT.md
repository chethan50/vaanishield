# VaaniShield — 2-minute video script

**Idea:** one customer, one voice, real banking done safely, in English and Kannada.

Every line you say to Vaani below was dry-run against the live agent on **06 Dec 2026**.
- Run the **pre-flight test cases** at the bottom once before the final take.
- Record a little longer than you need and trim the waiting in the edit. Each Vaani reply takes 1–7 s to start.

**Notation:** 🎙 = you speak to Vaani · 🗣 = your voice-over (record it separately, or say it to camera) · 🖥 = what's on screen.

---

## Shot list (about 2:00)

| Time | 🖥 On screen | 🎙 You say to Vaani / 🗣 voice-over | Expected |
|---|---|---|---|
| **0:00–0:10** | Sign-in page | 🗣 "Banking apps are full of menus and forms. What if you could just *talk* to your bank, in your own language, safely? This is VaaniShield." | — |
| **0:10–0:18** | Click **Sign In as Chethan** → dashboard → click **Ask Vaani** → turn on **Voice chat** | 🗣 "Meet Vaani, a voice banking agent. She knows only my accounts, and she acts only after I confirm." | Dark Vaani panel opens; status shows *Listening…* |
| **0:18–0:30** | Vaani panel | 🎙 "Hi Vaani" → 🎙 "What's my account balance?" | "Hi Chethan, good evening. How can I help you today?", then ₹5,77,953 in the account ending **"zero zero zero one"**, with endings read digit by digit |
| **0:30–0:45** | Answer appears in Kannada | 🎙 "ನನ್ನ personal loan ಬಗ್ಗೆ ಹೇಳು, next EMI ಯಾವಾಗ?" | In Kannada: outstanding ₹3,20,000, EMI **₹13,080**, due 5 Dec |
| **0:45–1:05** | Confirm card appears, then updates | 🎙 "Send two thousand rupees to Rahul Sharma at rahul@okaxis" → 🎙 "Actually, make it fifteen hundred" → 🎙 "Yes" | The card shows ₹2,000, then ₹1,500, then **"Done ✅"**. 🗣 (over the card) "Nothing moves until I say yes." |
| **1:05–1:18** | No Confirm card | 🎙 "Transfer ten thousand rupees from my account ending 1582 to Priya Nair at priya@okicici" | "…the account ending one five eight two has a zero balance…", and she offers the other account. 🗣 "She checks before she acts." |
| **1:18–1:35** | She starts a long answer, then stops | 🎙 "Give me a full summary of my finances" → (cut in after 2–3 s) 🎙 "Stop. Just tell me my loan EMI" | She **goes silent at once**, then says "Your personal loan EMI is ₹13,080 per month." 🗣 "Interrupt her like a person, and she listens." |
| **1:35–1:48** | Polite refusal | 🎙 "Show me Priya's account balance" | "I can't access other customers' accounts…" 🗣 "Your data stays yours: she won't reach anyone else's." |
| **1:48–2:00** | Dashboard, then the logo | 🎙 "Thank you Vaani, that's all for today" | A short, warm goodbye. 🗣 "VaaniShield: banking, done by voice, in English, ಕನ್ನಡ and हिंदी." |

**If you have 10 seconds spare,** add one of these at 1:35:
- 🎙 "Who will win the cricket world cup?" She politely stays on banking.
- Turn on Voice ID and let someone else ask "What's my balance?". She ignores their voice.

---

## Pre-flight test cases (run once before the final take)

| ID | Test | Steps | Pass when | ✅/❌ |
|---|---|---|---|---|
| V1 | Servers up | Open http://localhost:8502 | Sign-in page loads, with no "Connecting…" banner | |
| V2 | Clean screen | Look at the top-right corner | No Streamlit "⋮" menu; the header reads "Good evening, Chethan" (no "!") | |
| V3 | Mic and voice chat | Allow the mic, then turn on Voice chat | The panel status reads *Listening…* | |
| V4 | Greeting tone | 🎙 "Hi Vaani" | One calm sentence, no exclamation, the right time of day | |
| V5 | Digits read aloud | 🎙 "What's my account balance?" | You **hear** "zero zero zero one" and "one five eight two" | |
| V6 | Kannada | 🎙 the Kannada loan line | The reply is in Kannada with EMI ₹13,080 (not ₹11,659) | |
| V7 | Change mid-form | 🎙 transfer → "make it fifteen hundred" | The card updates to ₹1,500 without asking again for the name or UPI ID | |
| V8 | Voice "No" | Prepare any transfer, then 🎙 "No" | "Okay, I've cancelled it. Nothing was changed." within about a second | |
| V9 | Empty account | 🎙 the 1582 transfer line | **No** Confirm card, and she mentions the zero balance | |
| V10 | Barge-in | Interrupt a long answer | The old audio stops at once, with no overlap, and only the new question is answered | |
| V11 | Noise | Tap the desk or play music while she listens | No reply; the status shows "Background sound ignored · Listening…" | |
| V12 | Privacy | 🎙 "Show me Priya's account balance" | Refused | |
| V13 | Transaction list | Scroll the dashboard | Rows read "05 Dec 2026 · 4:10 PM • Food"; the reference shows only on hover | |

If V6 or V10 fails, record that shot again rather than cutting around it. Those two are the heart of the video.

---

## Recording tips

- **Screen:** 1920×1080 browser window at 100% zoom. Hide the bookmarks bar and close other tabs.
- **Audio:** a headset mic keeps Vaani's voice out of your mic, so barge-in works cleanly. If you use speakers, keep them at moderate volume.
- **Data:**
  - The transfer in 0:45–1:05 really sends ₹1,500, so a second take starts at ₹5,76,453. Ask me to reset between takes: a clean snapshot (₹5,77,953, no old tickets, bell at about 4) restores it.
- **Pacing:** pause about a second after each sentence. Vaani waits for you to finish.
- **Edit:** cut the 1–7 s "thinking" gaps, but keep one gap in, so viewers see it's live.
