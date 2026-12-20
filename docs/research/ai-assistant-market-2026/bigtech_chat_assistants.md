# Big-tech / frontier-lab general-purpose AI assistants (as of 2026-12-07)

Scope: ChatGPT (OpenAI), Gemini (Google), Claude (Anthropic), Microsoft Copilot, Meta AI / Muse (Meta), Grok (xAI), plus assistants of comparable scale (ByteDance Doubao, Alibaba Qwen, DeepSeek, Amazon Alexa+). Korea-specific products are excluded.

Reliability note for the report writer: this research ran on 2026-12-07. Many late-2026 facts reached me only through search-result summaries and secondary blogs, and model names in those (GPT-6 "Luna/Sol/Astra", Gemini 4 "Argon/Carbon/Neon/Hydrogen", Claude "Fable 5.2", Meta "Muse Spark") are not consistent across sources. Primary pages I fetched directly: chatgpt.com/pricing, claude.com/pricing, gemini.google/subscriptions (Korean edition), Alphabet's Q3 2026 CEO remarks. Items marked **[background, pre-2026 — not re-fetched]** come from my own training knowledge (cutoff mid-2026) and use the official URL as I remember it. They are context, not verified in this session.

## 1. What each offers as a "personal assistant" (memory, agents, browsing/computer use, email-calendar-docs, voice, scheduled tasks, apps/connectors)

### Takeaway
By late 2026 all frontier assistants have converged on the same feature set: persistent memory, connectors into mail, calendar and docs, voice, scheduled tasks and an agent that acts. They now compete on who owns the surface where actions happen. OpenAI has the broadest consumer stack: tasks, a proactive "Dots" assistant, apps and plugins, and Codex. Google has the deepest first-party data hooks (Gmail, Docs, Photos, Search AI Mode, Chrome, Android). Anthropic leads on desktop and work agents (Claude Code, Cowork, Claude in Chrome). Meta's Muse is a free consumer agent that runs in the cloud and does shopping and errands. Microsoft has pulled back from the personal-companion race.

### Cited Findings
**ChatGPT (OpenAI)**
- The current pricing page compares Free, Go, Plus and Pro on: memory ("Limited" → "Longer" → "Expanded" → "Maximum"); scheduled **Tasks** (not on Free, yes on Go/Plus, "expanded tasks" on Pro); **"Dots (proactive assistant)"** on Plus and Pro only; **Codex** ("Limited" on Free/Go, "Included" on Plus, "Expanded" on Pro); "Plugins included" on every tier; deep-research apps ("limited apps" on Free/Go, "full apps" on Plus/Pro); and context windows from 27K tokens (Free, Instant) to 400K (Pro, reasoning) — [ChatGPT pricing](https://chatgpt.com/pricing)
- Models listed on the pricing page: Free and Go get "GPT-6 Luna, GPT-5 Thinking Mini" and limited "Terra"; Plus gets "GPT-6.1 Sol, GPT-6 Astra, GPT-5.6 Sol"; Pro adds "GPT-5.6 Sol Pro" and unlimited text chat, subject to abuse guardrails — [ChatGPT pricing](https://chatgpt.com/pricing) (model names as rendered on the page; I could not confirm them elsewhere)
- [background, pre-2026 — not re-fetched] ChatGPT agent (agent mode, combining Operator browsing and deep research) launched July 2025 — [OpenAI](https://openai.com/index/introducing-chatgpt-agent/); ChatGPT Pulse (proactive morning briefs, Pro first) launched Sept 2025 — [OpenAI](https://openai.com/index/introducing-chatgpt-pulse/); Instant Checkout / Agentic Commerce Protocol launched Sept 2025 — [OpenAI](https://openai.com/index/buy-it-in-chatgpt/); Apps in ChatGPT / Apps SDK launched Oct 2025 — [OpenAI](https://openai.com/index/introducing-apps-in-chatgpt/); ChatGPT Atlas browser launched Oct 2025 — [OpenAI](https://openai.com/index/introducing-chatgpt-atlas/)

**Gemini (Google)**
- Free tier: auto model selection, image generation and editing, Deep Research, Gemini Live (voice and camera), Canvas, Skills, Gemini Notebook, limited Flow (Nano Banana Pro), 15 GB storage — [Google AI plans (KR page)](https://gemini.google/subscriptions/)
- AI Plus adds "Tasks in Gemini" and Gemini in Gmail. AI Pro adds Gemini in Gmail and Docs, "agent features" in Search, Google Antigravity (agentic coding) with expanded limits, and (US only) early access to **Personal Intelligence in AI Mode**. Ultra gets the "earliest access to Tasks in Gemini" and Project Genie — [Google AI plans (KR page)](https://gemini.google/subscriptions/)
- Alphabet's Q3 2026 CEO remarks: agentic features "launched first in the Gemini agent for enterprise" and are next coming to Search and the Gemini app, then Chrome, Android and Workspace, with agents as "a unifying layer across our products." The Gemini app "already handles complex, multi-step agentic queries" — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- AI Mode in Search: queries average three times the length of traditional searches, and one in five AI Mode searches globally use voice, images or documents — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- [background, pre-2026 — not re-fetched] "Personal Intelligence" (Gemini reasoning over the user's Gmail, Photos, YouTube and Search history, opt-in) launched in the Gemini app in Jan 2026 for paid US users — [Google blog](https://blog.google/products/gemini/); Gemini Agent (multi-step tasks such as inbox triage and bookings, Ultra first) launched with Gemini 3 in Nov 2025 — [Google blog](https://blog.google/products/gemini/gemini-3/)

**Claude (Anthropic)**
- On every consumer plan, including Free: memory, connectors, voice mode, web search, skills, Artifacts, file creation and code execution, Claude Design/Slides/Docs, desktop extensions, incognito chats, up to 1M context window (varies by model) — [Claude pricing](https://claude.com/pricing)
- Pro and above add Claude Code, Claude Research, **Claude in Chrome** (browser agent) and **Claude in Microsoft 365**, Claude Science, **"hand-off and scheduled tasks,"** Claude Data, and Sheets and Whiteboards (beta) — [Claude pricing](https://claude.com/pricing)
- Cowork (Claude doing file and desktop work as an agent) launched as a research preview in January 2026 and became generally available to all paid subscribers on macOS and Windows on April 9, 2026. Memory built from chat history was reported as made free to all users on March 2, 2026 — [Everything Anthropic shipped in 2026 (Substack timeline)](https://linas.substack.com/p/anthropic-claude-2026-every-launch-guide) (secondary)
- Claude Design launched as a preview for paid users on April 17, 2026 — [Wikipedia: Claude (AI)](https://en.wikipedia.org/wiki/Claude_(AI)) (secondary)

**Microsoft Copilot**
- Bloomberg (Sept 25, 2026): Microsoft is merging its consumer and workplace Copilot into one product aimed at corporate customers, "ceding the crowded market for personal chatbots to OpenAI, Alphabet Inc.'s Google and, now, Meta." The new version came out of a six-month engineering effort — [Bloomberg](https://www.bloomberg.com/news/articles/2026-09-25/microsoft-abandons-personal-ai-chatbot-race-with-copilot-reboot); [BNN Bloomberg](https://www.bnnbloomberg.ca/business/company-news/2026/09/25/microsoft-revamps-copilot-with-code-generation-agentic-ai-tools/)
- The rebooted Copilot adds code generation and agent tools ("Cowork", "Code"). A Microsoft executive was quoted as saying the company would not build "a Copilot that's like your personal companion" — [On The Wire summary of Bloomberg/GeekWire](https://onthewire.ai/article/daily-update-26-september-2026-microsoft-merges-its-consumer-and-work-copilots-i) (secondary)
- GeekWire: the consumer and business Copilot apps began merging ahead of a "super app" rollout, starting worldwide on mobile and web in mid-August and on Windows/Mac in mid-September 2026 — [GeekWire](https://www.geekwire.com/2026/microsoft-starts-merging-its-copilot-consumer-and-business-apps-in-advance-of-super-app-rollout/) (page returned 403; details via search snippet)
- [background, pre-2026 — not re-fetched] The Copilot Fall Release (Oct 2025) added long-term memory, Groups (up to 32 people), the "Mico" avatar, Copilot Health, connectors to Gmail/Google Drive/Outlook, and Copilot Mode/Actions in Edge — [Microsoft Copilot blog](https://www.microsoft.com/en-us/microsoft-copilot/blog/2025/10/23/human-centered-ai/)

**Meta AI / Muse (Meta)**
- Meta launched **Muse**, a personal AI agent, on Sept 8, 2026, first in the US on iOS, Android and the web, as its own app and inside WhatsApp. It can send emails, book travel and fill out forms, take on long-term goals, keep working after the app is closed, and ask for approval before it sends anything or buys something — [PBS NewsHour](https://www.pbs.org/newshour/nation/meta-launches-personal-ai-agent-muse-to-help-with-everyday-tasks); [Meta: Muse](https://ai.meta.com/muse/)
- Muse runs in a dedicated, isolated virtual machine per user. The app has a feed built from the user's connected Facebook and Instagram accounts and from the web. The WhatsApp version has no feed and no ideas tool — [CNBC, Sept 8, 2026](https://www.cnbc.com/2026/09/08/meta-personal-ai-agents-public-reckoning-privacy-safety.html)
- The Muse Spark model family now underpins the Meta AI app and website, and is rolling out to WhatsApp, Instagram, Facebook, Messenger and Meta's AI glasses — [eMarketer](https://www.emarketer.com/content/meta-debuts-muse-spark-power-ai-across-its-apps-raise-stakes-ai-driven-discovery)
- Reported to have expanded to Japan on Oct 23, 2026 — [search summary of secondary guides](https://almcorp.com/meta-muse-complete-guide-personal-ai-agent/) (unverified)

**Grok (xAI)**
- Grok's paid access is now bundled into "The X Subscription" (launched Oct 12, 2026), which combines Grok, Cursor (reportedly renamed "Grok Build" on Nov 30, 2026) and X Premium benefits. All paid tiers draw on one weekly usage pool shared across Grok and Cursor — [cellcog.ai](https://cellcog.ai/blog/the-x-subscription/); [gravity.fast](https://gravity.fast/blog/grok-pricing-explained/) (secondary blogs; xAI's own page not fetched)
- [background, pre-2026 — not re-fetched] Grok 4 and SuperGrok Heavy launched July 2025, along with "Companions" (animated avatar characters) and Grok Imagine (image/video). Grok is deeply integrated into X with real-time X data — [xAI news](https://x.ai/news/grok-4)

**Others of comparable scale**
- Amazon **Alexa+** (agentic voice assistant: smart home, bookings, shopping) reached all US customers on Feb 4, 2026, after a year of early access that "tens of millions" used — [About Amazon](https://www.aboutamazon.com/news/devices/alexa-plus-available-free-prime-members-us); [TechCrunch](https://techcrunch.com/2026/02/04/alexa-amazons-ai-assistant-is-now-available-to-everyone-in-the-u-s/)
- ByteDance **Doubao**, Alibaba **Qwen** and **DeepSeek** are the largest assistants in China (usage in section 3). Qwen ran a Lunar New Year 2026 subsidy push tied to Alibaba commerce, part of the "subsidy war" among Chinese tech giants — [Caixin Global](https://www.caixinglobal.com/2026-02-18/chinas-tech-giants-wage-lunar-new-year-subsidy-war-to-win-ai-users-102415756.html); [NPR](https://npr.org/2026/03/30/nx-s1-5760939/china-chatbot-industry-doubao-qwen-yuanbao)

### Inferences
- "Proactive + scheduled + background agent" is the 2026 battleground. ChatGPT has Tasks and Dots, Claude has scheduled tasks and hand-off, Gemini has Tasks in Gemini, and Muse keeps working in the background. The Free/$20 line now separates whether the assistant acts on its own: Dots is Plus-only and Claude's scheduled tasks are Pro-only.
- Coding agents have become a consumer-subscription feature, not just a developer product: Codex in ChatGPT tiers, Claude Code in Pro, Antigravity in Google AI Pro, Cursor/Grok Build in the X Subscription, and Code in the rebooted Copilot. The "$20 assistant" is turning into a general compute bundle.
- Distribution advantages differ in kind. Google and Meta own the data and surfaces (Gmail, Android, WhatsApp, Instagram). OpenAI owns the most direct-to-consumer habit. Anthropic leans on desktop and work. Microsoft's retreat leaves Windows/Office as an enterprise channel, not a consumer one.

### Gaps
- I could not fetch official late-2026 release notes for ChatGPT (what "Dots" does exactly, and whether Pulse and agent mode were renamed or folded into it). The pricing page names Dots but does not describe it.
- I did not confirm whether Gemini's Personal Intelligence is now generally available beyond AI Mode early access, or the exact scope of "Tasks in Gemini."
- No primary source on Grok's late-2026 agent and computer-use features beyond Cursor/Grok Build bundling.
- No primary Microsoft page describing exactly what free consumer Copilot users keep after the Sept 2026 reboot. One Japanese blog says a limited free chat remains — [note.com](https://note.com/akari_no_ai/n/n74bb21fd14a4?hl=en) (unverified).

## 2. Current pricing tiers (late 2026) and what each includes

### Takeaway
The market has settled into four price bands. There is an ad-supported or limited free tier, a sub-$10 entry tier (ChatGPT Go $8, Google AI Plus $4.99, X Plus $8), the ~$20 standard tier (ChatGPT Plus, Claude Pro, Google AI Pro, Muse $20, Alexa+ $19.99), and $100–$500 power tiers sold as usage multiples. Grok is the outlier at $30 for its main tier. ChatGPT is the only one of the big three confirmed to run ads, on its Free and Go tiers.

### Cited Findings
**ChatGPT**
- The pricing page did not render dollar amounts when fetched. It shows Free / Go / Plus / Pro ("From" price, three Pro usage tiers) and says Go "may include ads" — [ChatGPT pricing](https://chatgpt.com/pricing)
- Secondary guides (Dec 2026) list Free $0, Go $8, Plus $20, and Pro at $100 / $200 / $500 per month, scaling capacity up to 20x Plus — [theaicareerlab (Dec 2026)](https://theaicareerlab.com/blog/chatgpt-pricing-plans-explained); [aidailypost: "OpenAI launches $500 Pro"](https://aidailypost.com/news/openai-announces-12-billion-weekly-chatgpt) (secondary)
- Ads: OpenAI announced ad testing on Jan 16, 2026. Sponsored recommendations below answers reportedly started for US Free and Go users around Feb 9, 2026. Plus, Pro, Team/Business, Enterprise and Education stay ad-free — [Leanware](https://leanware.co/insights/chatgpt-ads); [aipresso timeline](https://aipresso.com/blog/chatgpt-plan-changes-2026) (secondary). OpenAI later described its ad-supported free tier as keeping ChatGPT available to "more than 1 billion weekly active users" (Aug 2026, per secondary reporting) — [toolbit](https://www.toolbit.ai/blog/chatgpt-closing-1-billion-weekly)

**Claude**
- Free $0; **Pro** $20/mo monthly or $17/mo billed annually ($200/yr); **Max** $100/mo (5x Pro usage, $100/mo API credits, priority at peak times); **Ultra** $200/mo (10x Pro weekly usage, no 5-hour limit for verified accounts, $200/mo API credits). Opus requires Pro or above. The top model ("Fable") comes through usage credits on Pro and is included up to 50% of weekly limits on Max and Ultra. Claude Code, Claude in Chrome, Research and Opus need Pro or above. Model training is opt-out — [Claude pricing](https://claude.com/pricing)
- Note: the pricing page now calls the $200 tier "Ultra". In 2025 the tiers were "Max 5x" ($100) and "Max 20x" ($200) — [Claude pricing](https://claude.com/pricing)

**Google (Gemini)**
- US: AI Plus $4.99, AI Pro $19.99, AI Ultra $99.99 (5x Pro limits) or $199.99 (20x). The Ultra price was reportedly cut from $249.99 and split into two tiers in May 2026 — [nocode.mba](https://www.nocode.mba/articles/gemini-pricing); [sentra.app (Dec 2026)](https://www.sentra.app/articles/google-ai-pro) (secondary, consistent across several sources)
- The Korean edition of Google's own page confirms the structure: AI Plus ₩7,500 (Gemini 4 Hydrogen, 2x free limits, Gemini in Gmail, 400 GB); AI Pro (Gemini 4 Neon and Hydrogen, 4x limits, Flow 1,000 credits, Antigravity, Gmail and Docs, 5 TB); AI Ultra ₩119,000 (5x Pro) or ₩300,000 (20x Pro), with Project Genie, YouTube Premium Family and 20 TB+ — [Google AI plans](https://gemini.google/subscriptions/)

**Microsoft Copilot**
- Consumer Copilot's premium features now come through Microsoft 365 Personal/Family/Premium. Usage-based billing for Cowork, Code and other new features is to be added to consumer M365 subscriptions "later this year" (2026). 365 Premium and Pro subscribers get a preview of the coding tool — [On The Wire (citing GeekWire/Bloomberg)](https://onthewire.ai/article/daily-update-26-september-2026-microsoft-merges-its-consumer-and-work-copilots-i) (secondary)
- [background, pre-2026 — not re-fetched] Microsoft 365 Premium ($19.99/mo) replaced Copilot Pro in Oct 2025 — [Microsoft 365 blog](https://www.microsoft.com/en-us/microsoft-365/blog/2025/10/01/meet-microsoft-365-premium-your-ai-and-productivity-powerhouse/)

**Meta (Muse / Meta AI)**
- Muse has a free tier plus $20 and $100 monthly subscription plans, depending on usage — [CNBC](https://www.cnbc.com/2026/09/08/meta-personal-ai-agents-public-reckoning-privacy-safety.html). Meta AI inside its apps remains free.
- Meta's CFO said on the Q3 2026 call that subscriptions are currently Muse's only revenue source. The plan: most people use it free, commerce tools take a transaction fee, businesses pay, and power users subscribe — [Motley Fool Q3 2026 transcript](https://www.fool.com/earnings/call-transcripts/2026/10/21/meta-meta-q3-2026-earnings-call-transcript/)

**Grok / X**
- The X Subscription (from Oct 12, 2026): Plus $8, Premium $30, Super $100, Ultra $200 per month (annual $80 / $300 / $1,000 / $2,000), with usage of 1x / 4x / 15x / 50x Plus. Premium ($30) is the successor to SuperGrok and bundles SuperGrok, Cursor Pro and X Premium+. New customers can no longer buy standalone SuperGrok, while existing subscribers keep it — [cellcog.ai](https://cellcog.ai/blog/the-x-subscription/); [opentweet.io](https://opentweet.io/blog/x-subscription-plans-explained-2026); [gravity.fast](https://gravity.fast/blog/grok-pricing-explained/) (all secondary; sources disagree on whether Plus includes Grok)

**Amazon Alexa+**
- Free with Prime. Non-Prime users pay $19.99/mo. A limited free text chat is available at Alexa.com and in the app. Since Aug 2026, Fire TV owners in the US get it at no extra cost, with limits — [About Amazon](https://www.aboutamazon.com/news/devices/alexa-plus-available-free-prime-members-us); [TechRepublic](https://techrepublic.com/article/news-alexa-plus-fire-tv-free/)

### Inferences
- $20 stays the anchor for every Western player, but the meaningful differences are now the top tiers sold as usage multiples (5x/10x/20x/50x) and the sub-$10 entry tiers aimed at emerging markets and ad monetization.
- Bundling is now the main way to compete on price: Google ties AI to storage and YouTube Premium, Amazon to Prime, xAI to X and Cursor, Microsoft to Office. OpenAI and Anthropic sell standalone. OpenAI adds ads, while Anthropic bundles API credits into Max and Ultra.

### Gaps
- No confirmed USD prices from chatgpt.com (the amounts did not render). The $8/$20/$100/$200/$500 figures come from secondary sources.
- xAI's official pricing page was not fetched. Grok tier contents are from blogs.
- No official US Google page was fetched. US prices come from consistent secondary sources.

## 3. Latest reported user numbers (WAU/MAU, paid subscribers) with dates

### Takeaway
ChatGPT is still the largest by a wide margin: about 900M weekly users and 50M paying subscribers (Feb 2026, confirmed), with later company statements of about 1.2B weekly users and over 100M paid seats (Sept–Dec 2026, less well sourced). Gemini app passed 1B monthly users (Oct 2026, company-reported). Meta's AI user counts span its family of apps and have not been cleanly updated in 2026. Claude, Copilot and Grok are an order of magnitude smaller on consumer reach. Doubao (about 419M MAU) is the largest outside the US.

### Cited Findings
**ChatGPT**
- 900M weekly active users and 50M paying subscribers, announced Feb 27, 2026 alongside a funding round — [TechCrunch](https://techcrunch.com/2026/02/27/chatgpt-reaches-900m-weekly-active-users); [Search Engine Land](https://searchengineland.com/chatgpt-900-million-weekly-active-users-470492)
- About 1B weekly users cited around Aug 2026 — [Yahoo Tech](https://tech.yahoo.com/ai/chatgpt/articles/chatgpt-tops-1b-weekly-users-191537749.html). 1.2B weekly users cited by Sam Altman at DevDay on Sept 29, 2026 — [aidailypost](https://aidailypost.com/news/openai-says-chatgpt-reaches-12-billion). One source describes the 1.2B figure as "collective" across OpenAI products rather than ChatGPT alone — [TechnologyChecker](https://technologychecker.io/blog/chatgpt-statistics) — so the sources conflict.
- About Dec 2026: "more than 1.2B weekly active users and more than 100M paid consumer and enterprise seats" — [Particle](https://particle.news/story/openai-says-chatgpt-tops-12-billion-weekly-users-as-tech-firms-urge-postquantum-upgrade); "ChatGPT paid users top 100 million" — [Streamline Feed](https://streamlinefeed.co.ke/news/chatgpt-paid-users-top-100-million-agents-reach-plus-tier) (secondary; I could not confirm on TechCrunch or OpenAI directly. Note that "seats" includes enterprise.)
- Sensor Tower (Feb 2026): ChatGPT app had about 440M DAU vs Gemini 82M and Copilot 6M — [Sensor Tower data via search summary of GeekWire/CNBC coverage](https://www.cnbc.com/2026/03/17/microsoft-copilot-ai-suleyman.html)

**Gemini**
- Over 1B MAU, "fastest-growing product in Google's history" (Q3 2026 call, Oct 28, 2026) — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- Trajectory: over 750M MAU (Q4 2025, reported Feb 4, 2026) → 950M (Q2 2026, July 22, 2026) → over 1B (Q3 2026) — [Alphabet Q4 2025 8-K](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000012/googexhibit991q42025.htm); [Alphabet Q2 2026 8-K](https://www.sec.gov/Archives/edgar/data/0001652044/000165204426000066/googexhibit991q22026.htm) (figures via search summary)
- First-party model APIs process about 32B tokens/minute, up 40% quarter on quarter and over 4x year on year (Q3 2026) — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- No Gemini paid-subscriber number was disclosed in the Q3 2026 remarks — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)

**Claude**
- Anthropic does not disclose consumer user counts. Paid consumer subscriptions "more than doubled" in early 2026, mostly on Pro, with Max sign-ups also growing. Third-party estimates of total consumer users ranged from 18M to 30M (March 2026) — [TechCrunch, Mar 28, 2026](https://techcrunch.com/2026/03/28/anthropics-claude-popularity-with-paying-consumers-is-skyrocketing/)
- Claude reached No. 1 on the US App Store in early March 2026, the first time it outranked ChatGPT there — [TechCrunch](https://techcrunch.com/2026/03/28/anthropics-claude-popularity-with-paying-consumers-is-skyrocketing/) (via search summary)
- Third-party traffic estimates disagree widely: about 104M app MAU (Similarweb, May 2026) vs about 245M monthly users across web and app (Sensor Tower, June 2026) — [parsnipp](https://parsnipp.com/ai-chatbot-users/claude/); [getpanto](https://www.getpanto.ai/blog/anthropic-ai-statistics) (low-quality aggregators; treat as rough)

**Microsoft Copilot**
- No official consumer count. Sensor Tower: 6M DAU (Feb 2026) and about 38.5M MAU (July 2026), compared with about 1B for ChatGPT — [GeekWire](https://www.geekwire.com/2026/microsoft-starts-merging-its-copilot-consumer-and-business-apps-in-advance-of-super-app-rollout/); [CNBC](https://www.cnbc.com/2026/03/17/microsoft-copilot-ai-suleyman.html). Nadella said in Jan 2026 that daily consumer Copilot app users had nearly tripled year over year — (search summary of the same coverage). A "150M MAU" claim has no source — [TrendingTopics](https://www.trendingtopics.eu/microsoft-shakes-up-ai-division-as-copilot-falls-behind-google-and-openai/)

**Meta**
- Q3 2026 (Oct 21, 2026): more than 10M people in the US and Canada had set up Muse agents within about six weeks. About 25% use it on a given day. Shopping is the biggest use case: over a quarter of Muse users shop through it, with an average purchase of over $200 — [Motley Fool transcript](https://www.fool.com/earnings/call-transcripts/2026/10/21/meta-meta-q3-2026-earnings-call-transcript/); [CNBC live](https://www.cnbc.com/2026/10/21/meta-earnings-q3-2026-live-updates.html)
- Meta AI's cross-app reach: 1B+ MAU was first reported in May 2025. A later "1.3B monthly" figure appears in Business of Apps. Search summaries say the "1B+" figure still circulating dates from 2025, and no clean 2026 company figure was found — [Business of Apps](https://www.businessofapps.com/data/meta-ai-statistics/). The standalone Meta AI app is estimated at 10–20M users (third-party).
- The Q3 2026 transcript reportedly mentions "15 million subscriptions and trials for Meta 1" — [Motley Fool transcript](https://www.fool.com/earnings/call-transcripts/2026/10/21/meta-meta-q3-2026-earnings-call-transcript/) (via search summary; product unclear, verify before use)

**Grok**
- I found no reliable 2026 official MAU or subscriber figures for Grok.

**Others**
- China (QuestMobile, Sept 2026): Doubao 419.08M MAU, Qwen 158.17M, DeepSeek 122.65M. Doubao DAU about 181M vs Qwen about 29M (Sept 30). Comprehensive AI assistants in all forms reach 1.157B users in China — [36Kr](https://eu.36kr.com/en/p/4033570288948355); [FourWeekMBA](https://fourweekmba.com/ai-bytedances-doubao-hits-419m-users-daily-base-6x-qwens/). China's AI-native apps had 499M MAU in May 2026 — [TechNode](https://technode.com/2026/07/14/questmobile-chinas-ai-native-apps-reach-499-million-monthly-active-users/)
- Alexa+: "tens of millions" used it during early access (as of Feb 2026). No later count was found — [About Amazon](https://www.aboutamazon.com/news/devices/alexa-plus-available-free-prime-members-us)

### Inferences
- These metrics are not comparable as reported: ChatGPT reports weekly users, Gemini monthly users, and Meta cross-app reach. A 1B-MAU Gemini is probably still well behind ChatGPT in engaged daily use (Sensor Tower, Feb 2026: 440M vs 82M DAU).
- Paid conversion is about 5–8% for ChatGPT (50M/900M in Feb 2026, about 100M seats/1.2B late 2026, though the latter includes enterprise seats).
- Claude's consumer story is about high revenue per user and paid growth, not reach.

### Gaps
- No official 2026 Meta AI MAU, Grok MAU, or Copilot consumer MAU.
- No Google One / Google AI paid-subscriber number for 2026.
- The 1.2B ChatGPT WAU figure (ChatGPT only vs all OpenAI products) and its exact date are unresolved.

## 4. Major launches and strategic moves, 2025–2026

### Takeaway
2026 was the year each company picked its lane. OpenAI went for scale and monetization (ads, $8 Go, $500 Pro, commerce, a hardware device in 2027). Google used distribution (Gemini 4, agents across Search, Chrome, Android and Workspace, cheaper Ultra). Anthropic went for work agents and premium users (Cowork, Claude Code, Chrome, Max/Ultra). Meta re-entered with the free commerce agent Muse. xAI bundled Grok into the X Subscription. Microsoft retreated from consumer chat to enterprise.

### Cited Findings
**OpenAI**
- Feb 27, 2026: funding round (reported as $110B) announced alongside 900M WAU — [TechCrunch](https://techcrunch.com/2026/02/27/chatgpt-reaches-900m-weekly-active-users); [Search Engine Land](https://searchengineland.com/chatgpt-900-million-weekly-active-users-470492)
- Jan–Feb 2026: ads on Free and Go in the US — [Leanware](https://leanware.co/insights/chatgpt-ads) (secondary)
- Pro split into $100 / $200 / $500 tiers — [aidailypost](https://aidailypost.com/news/openai-announces-12-billion-weekly-chatgpt) (secondary)
- Hardware: in Jan 2026 OpenAI said it was "on track" to unveil its first device (Jony Ive/io) in H2 2026 — [Axios](https://axios.com/2026/01/19/openai-device-2026-lehane-jony-ive). A July 2026 court filing reportedly says it won't ship before Feb 2027 and won't use the "io" name because of the iyO trademark dispute. Reporting describes a puck-sized device with cameras and sensors priced at about $300–400 — [Built In](https://builtin.com/articles/openai-device); [Wikipedia: io](https://en.wikipedia.org/wiki/Io_(company)) (secondary)
- [background, pre-2026 — not re-fetched] 2025: GPT-5 (Aug), ChatGPT agent (Jul), Pulse (Sep), Instant Checkout (Sep), Sora app (Sep–Oct), Apps SDK and AgentKit at DevDay (Oct), Atlas browser (Oct) — [OpenAI news](https://openai.com/news/)

**Google**
- Gemini 4 generation: "Gemini 4 Argon" launched about two weeks before Oct 28, 2026. "Gemini 4 Carbon", announced Oct 28, ranked #1 on the Artificial Analysis Intelligence Index at 59 at the time and is rolling out first to trusted cyber defenders. Genie 4 world model announced Oct 27 — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- Agents to roll out across Search, the Gemini app, Chrome, Android and Workspace — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/)
- Ultra price cut and two-tier Ultra (May 2026); AI Plus entry tier — [nocode.mba](https://www.nocode.mba/articles/gemini-pricing) (secondary)

**Anthropic**
- Cowork GA (Apr 9, 2026), memory free for all (Mar 2, 2026), Claude Design (Apr 17, 2026) — [Substack timeline](https://linas.substack.com/p/anthropic-claude-2026-every-launch-guide); [Wikipedia](https://en.wikipedia.org/wiki/Claude_(AI)) (secondary)
- New top tier "Ultra" ($200) and a top model ("Fable") available on Max and Ultra — [Claude pricing](https://claude.com/pricing). A secondary source says Claude Fable 5.2 came out Nov 9, 2026 — [Substack timeline](https://linas.substack.com/p/anthropic-claude-2026-every-launch-guide) (the timelines disagree)

**Microsoft**
- Mar 17, 2026 reorg: Jacob Andreou leads Copilot across consumer and commercial. Mustafa Suleyman moved to focus on "Superintelligence" models — [CNBC](https://www.cnbc.com/2026/03/17/microsoft-copilot-ai-suleyman.html)
- Sept 25, 2026: consumer Copilot folded into the workplace Copilot; Microsoft "abandons personal AI chatbot race" — [Bloomberg](https://www.bloomberg.com/news/articles/2026-09-25/microsoft-abandons-personal-ai-chatbot-race-with-copilot-reboot)

**Meta**
- Muse personal agent launched Sept 8, 2026. Muse Spark models now power Meta AI across its apps and glasses — [CNBC](https://www.cnbc.com/2026/09/08/meta-personal-ai-agents-public-reckoning-privacy-safety.html); [eMarketer](https://www.emarketer.com/content/meta-debuts-muse-spark-power-ai-across-its-apps-raise-stakes-ai-driven-discovery)
- Monetization model: free product, transaction fees from commerce, businesses pay, power users subscribe. Q3 2026 total costs and expenses up 68% year over year to $51.61B, mostly AI investment — [Motley Fool transcript](https://www.fool.com/earnings/call-transcripts/2026/10/21/meta-meta-q3-2026-earnings-call-transcript/); [KuCoin flash](https://www.kucoin.com/news/flash/meta-q3-2026-earnings-revenue-surpasses-expectations-free-cash-flow-turns-negative-amid-ai-investments)

**xAI**
- Oct 12, 2026: The X Subscription replaces SuperGrok for new customers and merges Grok, Cursor and X Premium. Cursor reportedly renamed Grok Build on Nov 30, 2026 — [cellcog.ai](https://cellcog.ai/blog/the-x-subscription/); [gravity.fast](https://gravity.fast/blog/grok-pricing-explained/) (secondary; some sources call the parent "SpaceXAI", which I could not confirm)

**Amazon / China**
- Alexa+ free with Prime for all US users (Feb 4, 2026); Fire TV expansion (Aug 2026) — [About Amazon](https://www.aboutamazon.com/news/devices/alexa-plus-available-free-prime-members-us); [TechRepublic](https://techrepublic.com/article/news-alexa-plus-fire-tv-free/)
- Doubao launched a paid version in 2026 and kept adding users. Qwen's MAU slipped from June to September after its Lunar New Year subsidy surge — [FourWeekMBA](https://fourweekmba.com/ai-bytedances-doubao-hits-419m-users-daily-base-6x-qwens/)

### Inferences
- Commerce is the emerging business model for free tiers: OpenAI Instant Checkout plus ads, Meta Muse transaction fees (purchases averaging over $200), Alexa+, Qwen-Taobao. Subscriptions alone do not pay for billion-user free tiers.
- Consolidation: Microsoft's exit shows that without an owned consumer surface or a frontier model lead, a general assistant struggles even with Windows distribution.
- Hardware remains mostly a promise in 2026. OpenAI's device slipped to 2027 or later, so Meta glasses and Alexa devices are the only shipping assistant hardware at scale among these players.

### Gaps
- No primary confirmation of ChatGPT's late-2026 model lineup (GPT-6 family) or the launch date of "Dots."
- No details found on Apple's Siri/Gemini partnership status in late 2026 (out of my search budget). The report writer should treat that as uncovered.

## 5. Strengths and weaknesses (reviews and benchmarks)

### Takeaway
Late-2026 reviews call the top three close in quality. ChatGPT is the broadest all-rounder with the richest plan ladder. Claude leads writing, long documents and coding, and sits at or near the top of intelligence indices. Gemini is best for people who live in Google apps and for multimodal work, and leads some indices with Gemini 4 Carbon. Copilot is criticized for falling behind, Meta for privacy, and Grok for safety and moderation.

### Cited Findings
- Artificial Analysis Intelligence Index (read Nov 11, 2026, per a third-party guide): Claude Fable 5.2 at 65, Gemini 4 Carbon 60, Claude Opus 5.5 59, GPT-6 Astra 57. Claude Opus 5.5 is cited as leading WebDev Arena — [benchlm.ai](https://benchlm.ai/blog/posts/best-ai-chatbot) (secondary). Google itself said Gemini 4 Carbon was #1 at 59 as of Oct 28, 2026 — [Alphabet Q3 2026 remarks](https://blog.google/company-news/inside-google/message-ceo/alphabet-earnings-q3-2026/). Leadership changed within two weeks.
- Value comparison at the $20 tier: Claude Pro 86.6, ChatGPT Plus 85.7, Google AI Pro 79.0 (one outlet's scoring) — [benchlm.ai](https://benchlm.ai/blog/posts/best-ai-chatbot) (opinion)
- ChatGPT is called the "best all-rounder" for the widest plan ladder and broadest feature set — [tech-insider](https://tech-insider.org/best-ai-assistant-6-picks-by-job-0-to-200-2026/). Gemini is the better pick for people who live in Google apps — [The Droid Guy](https://thedroidguy.com/best-ai-chatbot-compared-1299169) (blog-style reviews)
- Copilot "falls behind Google and OpenAI," which led to the March 2026 reorg — [TrendingTopics](https://www.trendingtopics.eu/microsoft-shakes-up-ai-division-as-copilot-falls-behind-google-and-openai/); Sensor Tower usage gap (6M DAU vs 440M ChatGPT, Feb 2026) — [CNBC](https://www.cnbc.com/2026/03/17/microsoft-copilot-ai-suleyman.html)
- Meta Muse faces a "public reckoning" over privacy and safety for personal agents. Meta answers with per-user isolated VMs and approval before purchases and emails — [CNBC](https://www.cnbc.com/2026/09/08/meta-personal-ai-agents-public-reckoning-privacy-safety.html)
- Claude's weaknesses implied by its pricing page: no image or video generation in the plan features, usage caps on 5-hour and weekly windows, and Opus/Chrome/Research paywalled at Pro — [Claude pricing](https://claude.com/pricing)
- ChatGPT's Free tier has a 27K context window (Instant) and ads (Free/Go), versus Claude's up to 1M context on all plans — [ChatGPT pricing](https://chatgpt.com/pricing); [Claude pricing](https://claude.com/pricing)

### Inferences
- Benchmark leadership changes every few weeks, so it does not separate the products for long. Distribution, data access and price bundling separate them more: Google owns your data, OpenAI owns your habit, Anthropic owns your desktop work, Meta owns your social graph and commerce.
- Grok's strengths (real-time X data, cheapest entry price at $8 for X Plus, coding bundle) and weaknesses (moderation controversies) are not well covered by sources found this session.

### Gaps
- I found no rigorous independent review from The Verge, Wirecutter or similar for late 2026. Most comparison sources are affiliate or blog reviews.
- No LMArena (text) leaderboard snapshot for Dec 2026 was retrieved.
- No reliable late-2026 source on Grok's review reception or safety incidents.
