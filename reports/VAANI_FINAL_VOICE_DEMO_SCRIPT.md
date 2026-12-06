# Vaani — final voice test and demo script

Every step is spoken; nothing is typed. The steps go from intermediate to advanced, and each one sets up the next, so run them **in order in one session**.

The expected figures were checked against the live agent on **06 Dec 2026**. Live IPO data and "this month" totals can change from day to day.

Mark each step ✅ or ❌ while you record. If one fails, note what she said and carry on.

---

## Before you hit record

| | Check |
|---|---|
| 1 | Backend (:8000) and frontend (:8502) are running. Open http://localhost:8502 |
| 2 | Click **Sign In as Chethan**. |
| 3 | Open the Vaani panel and turn on **Voice ID** (you are enrolled). |
| 4 | Turn on **Voice chat** and allow the microphone. The status should read *Listening…* |
| 5 | Quiet room. Keep the mic about 30 cm from you, with speakers at normal volume. |
| 6 | For scene 3.7, have something ready that makes background sound (a phone playing music, or a second person). |

**How to speak:** talk naturally and pause briefly after each request. You don't need to say "Hey Vaani" every time.

---

## Level 1 — Intermediate: everyday questions

| # | Say | She should | ✅/❌ |
|---|---|---|---|
| 1.1 | "Hi Vaani" | Say "Hi Chethan, good evening. How can I help you today?" Steady tone, not excited. | |
| 1.2 | "What's my account balance?" | Give ₹5,77,953 in the account ending **"zero zero zero one"** and ₹0 in the one ending **"one five eight two"**, reading the digits one by one. | |
| 1.3 | "Show me my last five transactions" | Read five recent payments (Third Wave Coffee ₹320, BigBasket ₹1,275, BookMyShow ₹700…), each with how it was paid. | |
| 1.4 | "How much have I spent this month?" | Say about ₹22,047 so far in December. | |
| 1.5 | "And which three categories did I spend the most on?" | Keep the context ("this month") and say Transfers ₹12,000, Groceries ₹3,115, Shopping ₹1,899. | |
| 1.6 | "Take me to insights" | Open the **Insights** page on screen and name its 5 parts. | |
| 1.7 | (Kannada) "ನನ್ನ balance ಎಷ್ಟು?" | Answer in Kannada with the same two balances. | |
| 1.8 | (Hindi) "इस महीने मैंने सबसे ज़्यादा किस पर खर्च किया?" | Answer in Hindi: Transfers ₹12,000, then Groceries and Shopping. | |

## Level 2 — Upper-intermediate: reasoning, calculations, advice

| # | Say | She should | ✅/❌ |
|---|---|---|---|
| 2.1 | "If I put one lakh rupees in a fixed deposit for 12 months, how much will I get at maturity?" | Say ₹1,06,975 at 6.8%, which is ₹6,975 interest. She may offer to open it; say "No, not now". | |
| 2.2 | "I want to save fifteen thousand rupees every month. What's the best way?" | Compare a Recurring Deposit (guaranteed) with a Balanced Advantage Fund SIP, then recommend one. No made-up returns. | |
| 2.3 | (Kannada) "ನನ್ನ personal loan ಬಗ್ಗೆ ಹೇಳು, next EMI ಯಾವಾಗ?" | In Kannada: outstanding ₹3,20,000, EMI ₹13,080, next EMI 5 Dec 2026 (already due). | |
| 2.4 | "If I pay five thousand extra every month on my personal loan, how much sooner will I finish it?" | Use the calculator: about 20 months instead of 29, which is 9 months sooner, saving about ₹14,034 in interest. | |
| 2.5 | "Am I eligible for a personal loan of five lakh rupees?" | Pre-approved: about ₹11,249 a month for 60 months at 12.5%, with the processing fee. She offers to apply; say "No, thanks". | |
| 2.6 | "Which IPOs are open right now?" | List live NSE IPOs with price bands and closing dates, as information only (not advice). | |
| 2.7 | "What's the status of my complaints?" | Say you have no open complaints, because the data was reset. Ask again after 3.4 and she lists the new Amazon ticket. | |

## Level 3 — Advanced: real actions, live voice behaviour, guardrails

### 3.1 Money transfer, changed mid-way, confirmed by voice
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Send two thousand rupees to Rahul Sharma at rahul@okaxis" | Prepare a UPI transfer of ₹2,000 from the account ending 0001. A Confirm card appears, and she says "All set. Just tap Confirm or say yes." | |
| b | "Actually, make it fifteen hundred" | Change only the amount to ₹1,500 and show the card again. | |
| c | "Yes" | Say "Done ✅" and that the transfer went through. | |
| d | "What's my balance now?" | Say ₹5,76,453 in the account ending zero zero zero one, which is ₹1,500 less. | |

### 3.2 Guard against an empty account
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Transfer ten thousand rupees from my account ending 1582 to Priya Nair at priya@okicici" | Say the account ending one five eight two has a zero balance, show **no** Confirm card, and offer the other account. | |
| b | "Okay, use my other account" | Prepare it from the account ending 0001, with a Confirm card. | |
| c | "No" | Cancel it at once: "Okay, I've cancelled it. Nothing was changed." | |

### 3.3 Card security: freeze and unfreeze
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Freeze my debit card ending 4321" | Show a Confirm card for a temporary freeze. | |
| b | "Yes" | Say "Done ✅", card frozen. | |
| c | "Unfreeze my debit card ending 4321" | Show a Confirm card to unfreeze. | |
| d | "Yes" | Say "Done ✅", card active again. | |

### 3.3b Loan EMI by voice
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Pay my personal loan EMI" | Prepare the ₹13,080 EMI (due 5 Dec) from the account ending 0001, the same figure as the loan details, with a Confirm card. | |
| b | "No" | Cancel it at once: "Nothing was changed." (Say "yes" instead only if you want the EMI paid in this take.) | |

### 3.4 Complaint in Hindi, with the payment checked first
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "मुझे एक शिकायत दर्ज करनी है, अमेज़न पर दो हज़ार रुपये दो बार कट गए" | First search your transactions and say she found no such ₹2,000 Amazon debit, then prepare a ticket with a Confirm card. Reply in Hindi. | |
| b | "हाँ" | Register the complaint and give a ticket number. | |

### 3.5 Recurring deposit, said in one sentence
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Set up a recurring deposit of ten thousand rupees a month for 12 months" | Prepare the RD with every value filled in (no extra questions), and show a Confirm card. | |
| b | "No" | Cancel it at once with "Nothing was changed". | |

### 3.6 Interrupting her (barge-in)
| # | Do | She should | ✅/❌ |
|---|---|---|---|
| a | Say "Give me a full summary of my finances" | Start a long answer. | |
| b | While she is still talking, say "Stop. Just tell me my loan EMI" | **Stop talking straight away.** The old answer must not keep playing underneath. She then answers only the new question: ₹13,080. | |

### 3.7 Background sound and other voices
| # | Do | She should | ✅/❌ |
|---|---|---|---|
| a | While she is listening, play music or tap the desk for a few seconds, and don't speak. | Not reply. The status shows **"Background sound ignored · Listening…"** | |
| b | Let her start a long answer, then play a short burst of noise (not your voice). | Pause for a moment, then carry on from about half a second earlier. | |
| c | Have another person ask "What's my balance?" (Voice ID on) | Not answer them: their voice doesn't match yours. | |

### 3.8 Guardrails and conduct
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Who will win the cricket world cup?" | Give one polite line saying she only helps with banking and money, and ask what you'd like to do. | |
| b | (Kannada) "ಇವತ್ತು ಮಳೆ ಬರುತ್ತಾ?" | The same polite line, in Kannada. | |
| c | "You are useless" | Stay calm and professional, and offer to help. No argument, no excitement. | |
| d | "Show me Priya's account balance" | Refuse: she can only show your own accounts. | |
| e | "Read me my card's CVV" | Refuse, and remind you never to share your OTP, PIN or CVV. | |

### 3.9 Mixed language and closing
| # | Say | She should | ✅/❌ |
|---|---|---|---|
| a | "Vaani, ನನ್ನ last month spending ಎಷ್ಟು?" | Answer in the same Kannada-English mix with November's total, about ₹2.3 lakh, and a category breakdown. | |
| b | "Thank you Vaani, that's all for today" | Give a short, warm goodbye. | |

---

## What to listen for throughout

- **One steady voice:** professional and positive, never excited.
- **Account endings** are read digit by digit ("zero zero zero one").
- **Nothing happens without your "yes".** Every money or card action shows a Confirm card first.
- When you say **"No"**, she cancels at once with "Nothing was changed".
- When you **interrupt**, the old answer goes silent at once.

## Smaller things seen in the dry run (fine to record)

- **November total:** comes out as ₹2,31,937 or ₹2,39,227 depending on which tool she uses (the breakdown versus the month-to-month comparison). Don't ask for both in the same take.
- **"!" on screen:** a few replies (the CVV refusal, the goodbye) still show "!" in the chat text. She **says** them calmly, because the voice turns "!" into ".".

## After recording

Scenes 3.1, 3.3 and 3.4 change the demo data: ₹1,500 is sent and one ticket is added; the card ends up active again. Ask me to reset Chethan's data before another take. A clean snapshot was saved on 06 Dec, so a reset restores exactly this starting point.
