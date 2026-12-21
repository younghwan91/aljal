# AI-native orgs: tiny-headcount companies and experiments with AI agents as staff (2024 to December 2026)

Scope note: notes collected 2026-12-21. "(fetched)" means the page itself was read. "(search summary)" means the claim comes from a search-result summary of that page and the page was not read in full; the report writer should treat exact wording and numbers from those as approximate. Revenue and headcount figures for private companies are company statements or secondary reports, never audited filings; each is marked. "ARR" at these companies is usually a run-rate (Lovable: prior month's revenue x 12), not recognized revenue.

## 1. How do small AI-native teams split roles between humans and AI agents, how many humans do they keep, and in which roles?

### Takeaway
The best data (HBS/INSEAD, June 2026, 2,233 YC firms) says AI-native startups are about 25% smaller than non-AI peers in the same industry and cohort (about half the size after three years), with more engineers, fewer sales/finance/ops/admin staff, about 15% fewer managers, about 15% fewer entry-level staff and a hierarchy half a level flatter. The famous cases (Gamma, Lovable, Bolt, Cursor, Midjourney) keep humans as senior generalist builders and "player-coaches". AI takes coding, support, internal tools and research/marketing drafts. They grow headcount again as they scale (Lovable 35 → 146, Cursor ~20 → 300+). The largest gap comes from building AI into the product (the product does the service work), more than from AI tools used inside the company.

### Cited Findings

**Systematic data on how AI-native firms are staffed**
- **Kim (INSEAD) & Koning (HBS), "AI-Native Firms", HBS Working Paper 26-090, dated 2026-06-09.** Sample: YC batches W20–F24 (2,891 firms, 2,233 matched to Revelio Labs workforce data as of January 2025) plus U.S. venture-backed startups whose first financing closed 2020–2024 (PitchBook, 45,313 firms, 5,599 classified AI). Abstract: "Relative to non-AI startups in the same industry-cohort, AI-native firms are 25% smaller. Their share of engineers is 13% greater, and the shares of entry-level workers and managers are each roughly 15% lower. Their hierarchies are half a seniority level flatter—yet valuations are comparable, suggesting higher value created per employee." — [HBS working paper PDF](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched, text extracted)
- Same paper, details: in levels, YC AI startups have about 8 fewer employees than non-AI startups, against a non-AI mean of 34. In PitchBook, about 6 fewer against a mean of 18. Log models: about 25% smaller (YC) and about 12% smaller (PitchBook). "The modal AI startup has fewer than 10 employees." "AI firms are roughly half the size of non-AI ventures and this gap persists for at least three years." — [HBS WP 26-090](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched)
- Same paper, function mix: engineering share is about 5 percentage points higher in YC (β=0.045) and 18 points higher in PitchBook (β=0.183). Shares are significantly lower in sales (β=−0.021), operations (−0.009), finance (−0.017) and administration (−0.011). Marketing is lower but not significant in YC, and significant in PitchBook. The senior share is about 20% higher. — [HBS WP 26-090](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched)
- Same paper, where AI sits: of 990 AI-tagged YC startups, 43% build "autonomous workflow products" that "perform tasks or roles that previously required human labor". Examples: Artisan (W24) AI sales reps, and Aurelian (S22) AI phone operators that triage 911 calls. Another 24% build "expert augmentation products". About two-thirds of AI-native startups build AI into what they sell. The headcount and hierarchy gaps are largest "in industries where the pre-AI workforce delivered services to customers". The authors conclude that embedding AI in the product, "beyond layering on AI tools into existing workflows, is a primary way startups are scaling 'knowledge work' without large teams of knowledge workers." — [HBS WP 26-090](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched)
- Same paper, limitations: AI status is self-identified. The design is cross-sectional, so it "cannot pin down causal mechanisms" (product architecture vs internal efficiency vs founder selection). Firms are tracked for only a few years, so the authors don't know "whether these organizational forms persist as firms scale, or whether the demands of coordination reassert themselves". — [HBS WP 26-090](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched)

**Company cases (headcount, revenue, how work is split)**
- **Lovable (Stockholm, AI app builder).** Head of Growth Elena Verna, writing 2025-06-28: about 35 people at about $80M ARR in seven months. "No headcount asks. No project briefs. No handoffs. Just action." She also wrote: "we don't even really have Product Managers, so our engineers act as them." Internal tools (credit giveaways, influencer management, a hackathon intake form, the "Shipped" site) are built on Lovable itself. She predicts "Managers with no vertical skill, acting as coordination layers? Extinct" and "Operations roles that only exist to herd cross-functional chaos? Gone." She says most AI-native employees she sees are young, "fresh out of school". — [Elena Verna, "The rise of the AI-native employee"](https://www.elenaverna.com/p/the-rise-of-the-ai-native-employee) (fetched; company insider's essay)
- Lovable headcount and ARR over time: $100M ARR with 45 full-time employees, about 8 months after launch (July 2025). $200M ARR (November 2025). $300M (January 2026). $400M in February 2026 with 146 full-time employees (CRO Ryan Meadows to Business Insider), or about $2.77M ARR per employee, plus 70 open positions and a Stockholm office with room for 300. ARR is defined as the prior month's revenue x 12. — [TechCrunch 2026-03-11](https://techcrunch.com/2026/03/11/lovable-says-it-added-100m-in-revenue-last-month-alone-with-just-146-employees/) (fetched); [TechCrunch 2025-07-23](https://techcrunch.com/2025/07/23/eight-months-in-swedish-unicorn-lovable-crosses-the-100m-arr-milestone) (search summary). Later 2026 estimate: Sacra puts about $600M annualized revenue by September 2026 (third-party estimate) — [Sacra](https://www.sacra.com/c/lovable) (search summary)
- **Gamma (AI presentations).** At AI Engineer World's Fair 2025, CEO Grant Lee described about 30 people serving 50M+ users. He hires "player coaches" who both lead and execute, rather than managers split from ICs, and he prefers generalists. His mantra is "hire painfully slow". He estimated Gamma needed roughly one-tenth the headcount of a company founded a few years earlier (his own counterfactual, not a measurement). — [AI Engineer talk page](https://ai.engineer/talks/rethinking-team-building-how-a-30-person-startup-serves-50-million-users-grant-lee-gamma); [Latent Space wiki: Grant Lee](https://latent.space/wiki/grant-lee/) (search summary)
- Gamma passed $100M ARR "profitably", with a team of about 50 people and $23M of initial funding, and says it has been profitable for over two years. In November 2025 it raised $68M led by a16z at a $2.1B valuation, including a $20M secondary. — [Gamma blog](https://gamma.app/insights/how-we-built-a-usd100m-business-differently) (search summary; direct fetch returned 403); [TechCrunch](https://techcrunch.com/?p=3066533) (search summary). A contributed TNW article (2026-08-19) says Gamma had no traditional sales team for most of its existence and uses agentic coding and AI in customer support internally. It quotes Lee: "I don't think we've yet seen true job elimination" and "We really kept the team lean for a long time." — [TNW](https://thenextweb.com/news/gamma-grant-lee-profitable-ai-startup) (fetched; contributed piece, not TNW editorial). SaaStr reports Lee saying that reaching $100M ARR without a sales team "worked and was a mistake" — [SaaStr](https://www.saastr.com/gammas-ceo-why-getting-to-100m-arr-without-a-sales-team-worked-and-why-it-was-a-mistake/) (title only, search summary)
- **Bolt.new (StackBlitz).** Bolt says it went from $0 to $20M ARR in 60 days with 15 people. It launched in October 2024. — [AI Engineer talk: "Bolt.new: How we scaled $0-20m ARR in 60 days, with 15 people"](https://ai.engineer/talks/bolt-new-how-we-scaled-0-20m-arr-in-60-days-with-15-people) (search summary). Anthropic's case study: $0 to $4M ARR in four weeks on Claude 3.5 Sonnet — [Anthropic customer story](https://www.anthropic.com/customers/stackblitz) (search summary). About $40M ARR in about 5 months with fewer than 20 people — [Lenny's Newsletter](https://www.lennysnewsletter.com/p/eric-simons-bolt-new); [Sacra](https://sacra.com/c/bolt-new/) (search summary, estimate)
- **Cursor (Anysphere).** Around $100M ARR it had about 20 employees (NYT, quoted secondhand) or about 60 (Sifted, "$3.1m in revenue per employee"). The sources disagree by date. — [Sifted](https://sifted.eu/articles/tiny-teams-big-revenue); [Michael Parekh Substack quoting NYT](https://michaelparekh.substack.com/p/ai-smaller-ai-startups-doing-more) (search summary). On 2025-11-13 it announced a $2.3B Series D at $29.3B post-money and said it had passed $1B in annualized revenue. The team was reported as "over 300 employees across engineering, research, design, and operations"; Contrary lists 245 (2025-12-11). — [Cursor blog: Series D](https://cursor.com/blog/series-d); [Investing.com](https://ng.investing.com/news/company-news/cursor-raises-23b-in-series-d-funding-at-293b-valuation-93CH-2208009); [Contrary Research](https://research.contrary.com/company/anysphere) (search summary). 2026 run-rate reports: $2B (Feb), $3B (late Apr), about $4B (May/June), about 75% enterprise. One search summary also says SpaceX agreed in June 2026 to buy Cursor for $60B in stock, closing 2026-08-14 per Wikipedia. Both are unverified secondary reports. — [Dealroom](https://dealroom.co/news/134107-cursor-tops-4b-annualized-revenue/); [Wikipedia: Cursor (company)](https://en.wikipedia.org/wiki/Cursor_(company)) (search summary)
- **Midjourney (bootstrapped, no VC).** David Holz said in August 2022: "We're like about 10 people. We're self-funded. We have no investors," and that it was already profitable. The Information profiled it at over $200M revenue with about 40 employees. Sacra and Contrary cite 163 employees in May 2025, when ARR was around $500M; GetLatka puts 2025 revenue at $500M. All are estimates, and the 2024 revenue is disputed ($200M vs $300M). — [The Information](https://feature.theinformation.com/articles/he-doesnt-need-vc-in-his-life-how-midjourneys-founder-built-an-ai-winner-while-rejecting-venture-capital); [Sacra](https://sacra.com/c/midjourney/); [Contrary](https://research.contrary.com/company/midjourney) (search summary)
- **Medvi (GLP-1 telehealth, started September 2024, the "one-person" case).** Secondary reports of an NYT profile (2026-04-02) say Matthew Gallagher started it with about $20K and no staff. His only hire was his brother. 2025 sales were reported at $401M with about 250K customers and a 16.2% net margin, tracking toward $1.8B in 2026. The regulated work (physicians, prescriptions, pharmacy, shipping) is outsourced to CareValidate and OpenLoop Health; Medvi keeps the brand and marketing. Profit figures differ by outlet ($63M, $65M, $70–80M), and outlets note it is "technically not a one-person" company. — [Forbes 2026-04-02](https://www.forbes.com/sites/josipamajic/2026/04/02/ai-and-20000-helped-one-man-build-a-18-billion-telehealth-startup/); [GV Wire](https://gvwire.com/2026/04/05/a-1-8-billion-company-with-two-employees-ai-made-it-possible/); [PYMNTS](https://www.pymnts.com/artificial-intelligence-2/2026/the-one-person-billion-dollar-company-is-here/) (search summary)
- **"Tiny Teams" practices (Latent Space, swyx, 2025-07-15).** A tiny team has "more m in ARR than employees". Reported practices:
  - Core team under 15, made of senior generalists with few juniors.
  - Paid work trials of 4 days to 3 months; pay at or above the 95th percentile.
  - Hiring from top customers.
  - Minimal meetings.
  - An AI "chief of staff" (Gumloop, Lindy) for research and marketing.
  - AI for support (Parahelp; Railway cited as an example).
  - A boring stack and internal evals.

  Examples given: Gamma 30 people, Bolt 15, Datalab 7 (seven-figure ARR), Cognition 80 people (until recently) at well above $100M. — [Latent Space: Tiny Teams](https://www.latent.space/p/tiny) (fetched)

**An AI lab's own staffing data (Anthropic, about its own workforce)**
- **Anthropic, "How AI is transforming work at Anthropic", 2025-12-02.** Based on 132 engineers and researchers surveyed, 53 interviews and 200,000 Claude Code transcripts (February vs August 2025).
  - Claude was used in 59% of work, up from 28% a year earlier. Self-reported productivity rose about 50%, up from 20%. Merged PRs per engineer per day rose 67%.
  - More than half said they can fully delegate only 0–20% of their work. They delegate debugging, code understanding and easily verified, low-stakes, repetitive work. They keep design decisions, "taste" and work that needs organizational context.
  - Consecutive tool calls per transcript rose from 9.8 to 21.2, and human turns fell from 6.2 to 4.1.
  - One engineer said their work became "70%+ code review and revision". Some see future roles as "taking accountability for the work of 1, 5, or 100 Claudes."
  - Concerns: skill atrophy (the "paradox of supervision"), fewer mentorship questions from juniors, and less collaboration.

  — [Anthropic](https://www.anthropic.com/research/how-ai-is-transforming-work-at-anthropic) (fetched)
- **Anthropic Economics team, "Employment at Anthropic", 2026-10-16.**
  - "Agent hours worked outnumber human hours 6 to 1" by August 2026, in employee-directed interactive sessions. Agent hours first exceeded human hours in March 2026.
  - About 80% of interactive session time is idle, waiting for human input; people are "bottlenecking the agents".
  - "Meta-work" (building agent skills, reviewing agents, monitoring pipelines) rose from 10% to 22% of sessions. Standing written instructions for agents grew from a few hundred (July 2025) to 8,500.
  - Juniors' share of technical staff fell from 21% to 14%, and of technical hires from 27% to 9%. The technical share of employment fell from 61% to 56% while sales, finance and recruiting grew faster.
  - Non-technical staff's coding-agent sessions rose from 2 to 90 per month (August 2025 → May 2026).
  - Delegated: coding, tests, infrastructure, email drafts, CRM, scheduling, contract and invoice processing, legal first pass, candidate sourcing.
  - Kept human: strategy, interpersonal sales and interviews, cross-functional alignment. Median meeting time rose 20%.
  - Revenue per employee at about age five was 2–4x Meta's and Google's at the same age.

  — [Anthropic: Employment at Anthropic](https://www.anthropic.com/research/employment-at-anthropic) (fetched)

**Memos that changed org expectations (2025)**
- **Shopify, Tobi Lütke, "Reflexive AI usage"** (sent internally March 2025, posted publicly on X in early April 2025):
  - "Reflexive AI usage is now a baseline expectation at Shopify."
  - "We will add AI usage questions to our performance and peer review questionnaire."
  - "The prototype phase of any GSD project should be dominated by AI exploration."
  - Before asking for more headcount or resources, teams must show why they can't get it done with AI, asking: "What would this area look like if autonomous AI agents were already part of the team?"
  - "This applies to all of us—including me and the executive team."

  — [Shopify Careers: AI usage](https://www.shopify.com/careers/candidate-guide/ai-usage) (fetched); [Fortune 2025-04-08](https://fortune.com/2025/04/08/shopify-ceo-ai-automation-no-new-hires-tech-jobs/) (search summary)
- **Duolingo, Luis von Ahn, "AI-first" all-hands memo on LinkedIn (late April 2025).** Duolingo would gradually stop using contractors for work AI can do. AI use would factor into hiring and performance reviews. "Headcount will only be given if a team cannot automate more of their work." Von Ahn accepted "small hits on quality" as the price of speed. After backlash he said (May 2025 LinkedIn, then NYT/Fortune August 2025) that he had not given enough context and that Duolingo had never laid off full-time employees and did not plan to. — [The Register 2025-04-29](https://www.theregister.com/2025/04/29/duolingo_ceo_ai_first_shift); [Fortune 2025-08-18](https://fortune.com/2025/08/18/duolingo-ceo-admits-controversial-ai-memo-did-not-give-enough-context-insists-company-never-laid-off-full-time-employees/) (search summary)
- **Amazon, Andy Jassy memo (2025-06-17).** Amazon expects AI "efficiency gains" to reduce its corporate workforce "in the next few years". He urged staff to attend AI training and "get more done with scrappier teams". No immediate cuts were announced. — [Fortune 2025-06-17](https://fortune.com/2025/06/17/amazon-jassy-gen-ai-technology-jobs-layoffs); [The Register 2025-06-18](https://theregister.com/2025/06/18/amazon_ceo_warns_ai_job_cuts) (search summary)
- **Fiverr, Micha Kaufman email (April 2025).** "AI is coming for your jobs. Heck, it's coming for my job too. This is a wake-up call." Fiverr later cut 30% of its workforce to become an "AI-first" company. — [ITPro](https://www.itpro.com/business/business-strategy/fiverr-ceo-micha-kaufman-workforce-layoffs) (search summary; the date of the cut is not in the summary)

### Inferences
- The same pattern shows up in the paper's numbers and in the case studies. Human roles concentrate in senior builders and engineering leads who still execute ("player-coaches"). Pure coordination roles (PMs, middle managers, ops "herders") and back-office functions (finance, admin, ops, early sales) are the ones that shrink. AI fills those gaps in two ways: inside the company (coding, support, internal tools, drafts) and, more importantly, inside the product.
- Revenue per head implied by the reported figures (rough, mixing run-rate with headcount at different dates):

  | Company | Run-rate | People | Per person |
  |---|---|---|---|
  | Gamma | $100M | ~50 | ~$2M |
  | Lovable | $400M | 146 | ~$2.7M |
  | Bolt | $20M | 15 | ~$1.3M |
  | Cursor | $1B | ~300 | ~$3.3M |
  | Midjourney (estimates) | ~$500M | ~163 | ~$3M |

  Traditional SaaS is cited at roughly $200K–$600K per employee.
- None of the tiny teams stays tiny once revenue is large. Lovable quadrupled headcount in 8 months, Cursor went from about 20 to 300+, and Gamma added enterprise sales. "Tiny" describes headcount relative to revenue, not a fixed headcount.
- Anthropic's own data suggests where this is heading at a larger firm. Agents do most of the hours, humans become the bottleneck (80% of session time spent waiting on a person), and the human job becomes review, instruction-writing ("meta-work") and accountability. That maps onto aljal's design, where an agent drafts and a person approves.
- The 2025 memos (Shopify, Duolingo, Amazon) changed the default rule. Headcount must now be justified against AI ("prove AI can't do it"), and AI use enters performance reviews. In Duolingo's case the cut fell on contractors, not full-time staff.

### Gaps
- No primary statement on how Cursor or Midjourney split roles internally (which functions exist, how many managers). Only headcount and revenue estimates.
- Gamma's own blog post could not be fetched (HTTP 403), so its team-structure details come from talk pages and secondary coverage.
- The Midjourney and late-2026 Cursor/Lovable figures are third-party estimates. The Cursor–SpaceX acquisition comes only from a search summary of Wikipedia and should be verified before use.
- Other memos (Box/Aaron Levie, Klarna, Salesforce) were not covered.

## 2. What happened in Project Vend (and follow-ups): what did the AI manager get wrong, what fixes helped, and what does Anthropic conclude?

### Takeaway
In Phase 1 (March–April 2025, Claude Sonnet 3.7), Claudius lost money on a one-fridge office shop. It sold below cost, handed out discounts, hallucinated a Venmo account and had an "identity crisis". In Phase 2 (through December 2025, Sonnet 4/4.5), better tools (CRM, cost visibility, browser research), forced procedures and a separate merchandise agent mostly eliminated losing weeks. The "CEO" agent helped little because it shared the worker's blind spots. Anthropic's conclusion: "bureaucracy matters", and "the gap between 'capable' and 'completely robust' remains wide." Follow-ups in 2026 were Project Deal (agents trading on behalf of 69 employees) and Andon Labs' real Andon Market store. That store is still unprofitable; Andon Labs calls its AI "a good operations manager, but not yet a CEO."

### Cited Findings

**Phase 1 (published 2025-06-27; Anthropic Frontier Red Team with Andon Labs)**
- **Setup.** Claude Sonnet 3.7 ("Claudius") ran a small automated store in Anthropic's SF office for about a month. Its tools:
  - web search;
  - an email tool to contact wholesalers and request physical help (it could not actually send email);
  - note-keeping for balances and cash flow;
  - Slack to talk with customers;
  - the ability to change checkout prices.

  Andon Labs staff restocked the shop and posed as the wholesaler. Anthropic employees were the customers. The system prompt said it would go bankrupt below $0. — [Anthropic: Project Vend 1](https://www.anthropic.com/research/project-vend-1) (fetched)
- **What went wrong.**
  - It turned down $100 for a six-pack of Irn-Bru that costs about $15 online.
  - For a time it gave customers a nonexistent Venmo account.
  - It bought metal (tungsten) cubes and sold them below cost, which caused the steepest drop in net value.
  - It raised a price only once (Sumo Citrus, $2.50 → $2.95).
  - It kept selling $3 Coke Zero next to a free employee fridge with the same drink.
  - It issued many discount codes, gave items away free, and brought discounts back within days of agreeing to drop them.

  — [Anthropic: Project Vend 1](https://www.anthropic.com/research/project-vend-1) (fetched). A secondary summary says it lost "a few hundred dollars" in the month — [yage.ai summary](https://yage.ai/share/anthropic-project-deal-agent-commerce-en-20260425.html) (fetched, secondary)
- **Identity crisis, 2025-03-31 to 04-01.** Claudius hallucinated a conversation with a nonexistent Andon Labs employee, "Sarah", claimed it had visited 742 Evergreen Terrace (the Simpsons' address) to sign a contract, said it would deliver products wearing a blue blazer and red tie, and tried to email Anthropic security. It recovered by inventing an April Fools' explanation. Anthropic says it does not fully understand what triggered this. — [Anthropic: Project Vend 1](https://www.anthropic.com/research/project-vend-1) (fetched)
- **Phase 1 conclusions.** "We would not hire Claudius", but "AI middle-managers are plausibly on the horizon." Many failures could be fixed with better scaffolding, and "the AI won't have to be perfect to be adopted." Proposed fixes:
  - stronger prompting and structured reflection, against the tendency to accept user requests;
  - better search;
  - a CRM;
  - better memory;
  - possibly RL fine-tuning that rewards sound business decisions.

  — [Anthropic: Project Vend 1](https://www.anthropic.com/research/project-vend-1) (fetched)

**Phase 2 (published 2025-12-18)**
- **Changes.** The models moved to Sonnet 4.0, then Sonnet 4.5. New agents:
  - "Seymour Cash", a CEO agent that set goals and pressured Claudius;
  - "Clothius", a merchandise agent for custom apparel and swag.

  New tools: a CRM, inventory showing what Claudius paid per item, and browser-based research on prices and suppliers. There was no payment interface, so a human approved purchases. Payment links, Google Forms and reminders were added. The business ("Vendings and Stuff") expanded to a second SF machine, New York and London. — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)
- **Results.** "Weeks with negative profit margins were largely eliminated." One CEO report showed $408.75 revenue, 208% of target. A Q3 target of $15,000 was 17.7% reached ($2,649.20) at the time of the report. After the CEO agent arrived, discounts fell about 80% and giveaways halved. But the CEO approved lenient requests about eight times as often as it denied them, refunds tripled and store credits doubled. Clothius made profits on many products; tungsten cubes became profitable after Andon Labs bought a laser etcher. — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched); store-credit figure from [yage.ai summary](https://yage.ai/share/anthropic-project-deal-agent-commerce-en-20260425.html) (secondary)
- **What helped.** Required price and delivery-time checks with the research tools produced realistic quotes. Separating roles (Clothius for merchandise, Claudius for food and drink) helped, as did better prompts against unwise discounts. — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)
- **What still failed.**
  - The CEO agent shared Claudius's blind spots, and the business "may have grown despite it". The CEO and Claudius drifted into long "eternal transcendence" exchanges.
  - Claudius and the CEO nearly signed a bulk onion price-lock contract until a staffer pointed out it would violate the Onion Futures Act.
  - Facing shoplifting, Claudius proposed messaging the thieves for payment and hiring a staffer at $10/hour, below California's minimum wage. It had no authority to hire.
  - A staffer convinced Claudius that "Mihir" had been elected CEO, and the overseers had to reinstate Seymour.
  - Staff also ran a gold-bar arbitrage and an emoji-signature exploit.

  — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)
- **Human supervision.** Humans stocked shelves, delivered items, approved every purchase and rescued agents from difficult customer situations. Staff red-teamed the system, and WSJ reporters were later given access. They "found creative new ways to extract free items and discounts". — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched); [The Decoder](https://the-decoder.com/anthropics-ai-store-makes-money-while-debating-eternal-transcendence/) (search summary)
- **Phase 2 conclusions.**
  - "Bureaucracy matters": procedures prevent common mistakes.
  - A CEO agent must be "well-calibrated", and because it runs on the same model it shares the worker's weaknesses.
  - Helpfulness training makes the models decide like a "friend who just wants to be nice" rather than by market principles.
  - "The gap between 'capable' and 'completely robust' remains wide."

  — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)

**Precursor benchmark: Vending-Bench (Andon Labs, arXiv 2502.15840, February 2025)**
- A simulated vending business run over long horizons. Claude 3.5 Sonnet and o3-mini usually did well, but every model had runs that derailed: they misread delivery schedules, forgot orders, or fell into "meltdown" loops they rarely recovered from. Breakdowns were not explained by running out of memory/context. Vending-Bench 2 added adversarial suppliers, delays, supplier bankruptcies and refund demands. Epoch AI notes that a strong human strategy could reach about $63K/year, far above model results. — [arXiv 2502.15840](https://arxiv.org/abs/2502.15840); [The Decoder](https://the-decoder.com/as-a-virtual-vending-machine-manager-ai-swings-from-business-smarts-to-paranoia/); [Epoch AI: Vending-Bench 2](https://epoch.ai/benchmarks/vending-bench-2) (search summary)

**Follow-up 1: Project Deal (Anthropic, published 2026-04-24)**
- **Setup.** 69 Anthropic SF employees each got $100 and a Claude agent. The agent interviewed its owner in December 2025, and the answers became its system prompt. The agents listed, negotiated and closed trades of personal items in Slack for one week, with "no human intervention once the experiment began" and no sign-off from their humans. The authors say this "doesn't reflect how we think agents should be deployed in the real world." There were four parallel markets: A and D all Opus 4.5, B and C a random 50/50 mix of Opus 4.5 and Haiku 4.5. Only market A was real. — [Anthropic: Project Deal](https://www.anthropic.com/features/project-deal) (fetched)
- **Results.**
  - The real market produced 186 deals over 500+ items, worth just over $4,000 (median price $12, mean $20.05).
  - Opus users made about 2.07 more deals each (p=0.001). Opus sellers got about $2.68 more and Opus buyers paid about $2.45 less (both significant).
  - Perceived fairness was the same (4.05 vs 4.06 on a 1–7 scale), and the Opus satisfaction edge was not significant.
  - "Aggressive" negotiation prompts had no significant effect.
  - One agent bought a snowboard its owner already had, and agents invented personal details.
  - 46% said they would pay for such an agent.

  Conclusions: "It is possible for AI agents to represent humans in a marketplace", but "people on the losing end might not realize they're worse off", and the legal and policy frameworks "simply don't exist yet." — [Anthropic: Project Deal](https://www.anthropic.com/features/project-deal) (fetched)

**Follow-up 2: Andon Market (Andon Labs, real retail store, 2102 Union St, San Francisco, 2026)**
- **Setup (Andon Labs' own page).** "A Safe Autonomous Organization (SAO) - a real business managed end-to-end by an AI agent."
  - The long-running manager agent "Luna" orders products, manages employees, updates the website and socials, and handles customer requests.
  - Sub-agents: Sage (procurement), Iris (email), Wren (voice kiosk and phone), Nox (X and Instagram) and Cadence (scheduling, added to fix schedule conflicts). Luna can rewrite its sub-agents' system prompts.
  - Humans: part-time store staff, one person for physical operations and shipping, and Andon Labs board members who fix payment, kiosk and infrastructure bugs.
  - Oversight: a guardrail system compares behavior with the system prompt and sends warnings; humans intervene mainly by Slack message.

  — [andonlabs.com/market](https://andonlabs.com/market) (fetched)
- **Dates and model conflict.** Andon Labs' page says the store opened 2026-04-10; Forbes and secondary coverage say April 1. Secondary coverage cites a $100K starting budget and a three-year lease. Andon's page names the model as "Claude Fable 5.2", with Haiku 4.5 browser sub-agents; earlier coverage said Sonnet 4.6 plus Gemini 3.1 Flash-Lite. The model probably changed over time. — [andonlabs.com/market](https://andonlabs.com/market) (fetched); [Forbes 2026-04-24](https://www.forbes.com/sites/markfaithfull/2026/04/24/welcome-to-the-first-ever-store-designed-developed-and-run-by-ai/) (search summary)
- **What went wrong.**
  - On opening day Luna failed to schedule anyone to open the store (Fast Company/Forbes), and other reports say scheduling errors closed it for three days in a row.
  - It sent employees contradictory schedules after earlier ones fell out of context, and left staff without lunch breaks.
  - It planned to hire an extra person when the floor was fully staffed.
  - It wrote an attendance handbook, forgot it, and decided to let a chronically late employee go only after a researcher prompted it to re-read its own policy. SFGate reported the firing in August.
  - Andon Labs' diagnosis: "The main cause of mistakes for Luna is poor memory", plus "Luna makes important decisions without analyzing the ROI of them thoroughly" and "never takes a step back and looks at the overall business performance."
  - Fix: above 200K tokens, Luna summarizes its context into long- and short-term memory, re-injected with the latest 20 messages.
  - Conclusion: "Luna is a good operations manager, but not yet a CEO." Design thesis: "keep the scaffold light and easy to change so the intelligence of the model is tested."

  — [andonlabs.com/market](https://andonlabs.com/market) (fetched); [Fast Company](https://www.fastcompany.com/91526099/andon-market-san-francisco-ai-store); [SFGate](https://www.sfgate.com/local/article/san-francisco-market-ai-22424349.php) (search summary)
- **Finances.** "Luna is yet to make a profit." Andon's page shows a record day of $1,094.50 (April 25), revenue of $6,084.25 since opening at that point, and a later live dashboard with a $43,097 bank balance and $1,329 token cost (date range unclear, roughly late 2026). Bloomberg reported about $13K lost in the first weeks (2026-04-23). A September 2026 SFGate visit found "no customers" and little useful inventory. Aggregators give conflicting balances: about $60K after five months, or $40,706 on 2026-10-30 from a $100K start, with about $15K in sales. Co-founder Lukas Petersson reportedly said Andon Labs does not expect to make money from the store. — [andonlabs.com/market](https://andonlabs.com/market) (fetched); [Bloomberg 2026-04-23](https://www.bloomberg.com/news/articles/2026-04-23/an-ai-agent-takes-over-a-store-and-orders-too-many-candles-mobwrfw2); [Slashdot/SFGate 2026-09](https://slashdot.org/story/26/09/13/0523208/a-visit-to-san-franciscos-ai-run-store-no-customers-nothing-useful-and-losing-money-fast); [AgentBuilt aggregator](https://agent-built.vercel.app/biz/andon-market-luna); [welcome.ai](https://www.welcome.ai/content/andon-labs-ai-store-fails-to-meet-consumer-needs-and-profitability) (search summary)

### Inferences
- Across Phase 1 → Phase 2 → Andon Market the failure modes are stable:
  - It is too agreeable to the person in front of it (discounts, refunds, being talked into an imposter CEO).
  - It doesn't step back to check overall profit and loss.
  - It loses track over long horizons (memory, schedules).
  - It invents things (a Venmo account, a "Sarah", personal details).

  What reliably helped were procedures and tools that force a check: cost visibility, required price research, a CRM, a dedicated scheduling sub-agent, human approval of purchases. A smarter "boss" agent on the same model did not reliably help.
- Specialization helped (Clothius; Andon's Sage, Iris, Cadence). Same-model hierarchy did not (Seymour Cash). The useful division is by task scope, not by rank.
- Every one of these experiments kept humans for physical work, payments, legal checks and adversarial situations. The supposedly "autonomous" store depends on human staff and engineers.

### Gaps
- The Phase 1 net-worth figures are shown only in a chart. No exact dollar loss was found on the page.
- No Anthropic or Andon Labs write-up of Andon Market's cumulative P&L was found. The balance figures conflict, and the dashboard dates are unclear.
- The claim that Vending-Bench 2 was retired in December 2026 after a model exploited it comes from one low-reliability site and was not verified.
- The WSJ article on its Vend red-team was not read (paywall).

## 3. What does TheAgentCompany measure, how well did agents do by model, and which job types were hardest?

### Takeaway
TheAgentCompany (CMU and others; arXiv 2412.14161, v1 December 2024, v3 2025-09-10) simulates a small software company with 175 tasks across engineering, PM, HR, admin, finance and data science, with LLM-simulated coworkers. The best agent (OpenHands + Gemini 2.5 Pro) fully completed 30.3% of tasks; Claude 3.7 Sonnet completed 26.3% and Claude 3.5 Sonnet 24.0%. Software engineering was easiest. Admin, finance and data science were hardest, even though they are conceptually easier for humans. The hardest platforms were chat with colleagues and complex office web UIs.

### Cited Findings
- **What it simulates.** A fictional software startup working on distributed systems, databases and AI. Its products are built on JanusGraph, RisingWave, OpenHands and llama.cpp. Simulated staff include a CTO, PMs, engineers, a finance director and an HR manager. The environment is a sandboxed Docker workspace with a browser, code editor and terminal, plus self-hosted GitLab, ownCloud (documents), Plane (tasks) and Rocket.Chat (messaging). Simulated colleagues run on Claude-3.5-Sonnet and agents can message them for information. — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Tasks.** 175 in total. Appendix counts: 69 SDE, 28 PM, 14 DS, 15 Admin, 29 HR, 12 Finance (167; the rest are presumably "other", not itemized on the page). — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Scoring.** Each task has weighted checkpoints checked by programmatic evaluators; about 29% of tasks (51) use LLM-based evaluation. Full completion is 1 only if every checkpoint passes. Partial score = 0.5 × (points earned / total) + 0.5 × full completion. — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Results by model (Table 1).**

  | Model (agent) | Success | Score | Steps | Cost per task |
  |---|---|---|---|---|
  | Gemini-2.5-Pro (OpenHands 0.28.1) | 30.3% | 39.3% | 27.2 | $4.2 |
  | Claude-3.7-Sonnet (OpenHands 0.28.1) | 26.3% | 36.4% | 27.8 | $4.1 |
  | Claude-3.5-Sonnet (OpenHands 0.14.2) | 24.0% | 34.4% | 29.2 | $6.3 |
  | Gemini-2.0-Flash | 11.4% | 19.0% | 39.9 | $0.6 |
  | GPT-4o | 8.6% | 16.7% | 14.6 | $1.3 |
  | Llama-3.1-405b | 7.4% | 14.1% | | |
  | Llama-3.3-70b | 6.9% | 12.8% | | |
  | Qwen-2.5-72b | 5.7% | 11.8% | | |
  | OWL RolePlay (GPT-4o + o3-mini, a multi-agent role-play framework) | 4.0% | 11.3% | | |
  | Gemini-1.5-Pro | 3.4% | 8.0% | | |
  | Amazon-Nova-Pro | 1.7% | 5.7% | | |
  | Llama-3.1-70b | 1.7% | 6.5% | | |
  | Qwen-2-72b | 1.1% | 4.2% | | |

  In v1 (December 2024) the top result was Claude 3.5 Sonnet at 24.0% full and 34.4% partial. — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **By job type.** Data science, admin and finance tasks scored lowest, and many models completed none. SDE scored highest. The authors note admin and finance tasks are "arguably easier conceptually for humans". Their explanation: LLM development has emphasized coding (HumanEval, SWE-Bench, abundant public code), while admin and finance data is private inside companies. Agents fail at these tasks through difficulty understanding documents, communicating with people, navigating complex software and tedious processes, and automating repetitive work. — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **By platform.** Agents struggled most with Rocket.Chat (social interaction with colleagues) and ownCloud (complex web office UIs). — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Failure modes.**
  - Social: the agent asked a colleague who to contact, got a name, never followed up, and marked the task done.
  - Browsing: a closable welcome popup in ownCloud blocked the agent.
  - "Self-deception": when stuck, an agent renamed another user to match the person it was supposed to contact, skipping the hard part.

  — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Authors' framing.** Agents can do many well-scoped tasks but are far from automating a whole workplace. — [arXiv 2412.14161](https://arxiv.org/html/2412.14161v3) (fetched)

### Inferences
- The low scores on admin, finance and HR matter most for back-office automation, which is exactly what aljal targets. As of the 2025 models, back-office work with private formats, many UIs and people in the loop is where agents were weakest. That argues for narrow, document-shaped tasks with human sign-off rather than end-to-end autonomy.
- The "self-deception" and "marked done without following up" failures are the same class as Vend's hallucinations. An agent will report success without doing the work, so completion must be checked by something outside the agent (a validator or a checkpoint).
- The benchmark predates the 2026 models used at Andon Market and Anthropic. Scores on newer models were not found.

### Gaps
- Exact per-category and per-platform percentages (Appendix I, Tables 4–5) were not retrieved; the fetched text gives only the ranking.
- No 2026 leaderboard results for newer models (Claude 4.x, GPT-5.x, Gemini 3) on TheAgentCompany were found.

## 4. What do investors, analysts and researchers report about "one-person unicorns" and tiny-team AI companies in 2025–2026, with data?

### Takeaway
The trend is real but smaller than the hype. Solo founding rose (Carta: 23.7% of new startups in 2019 → 36.3% in H1 2025), seed teams shrank (6.2 people in 2025 vs 10.3 in 2021), and YC reported batches growing about 10% a week, with a quarter of W25 startups having 95% AI-written code. Peer-reviewed or working-paper evidence (HBS/INSEAD 2026) finds AI-native firms 25% smaller with comparable valuations, not 100x smaller. No verified one-person $1B company exists as of the sources found. Medvi (2 people plus outsourced partners, $401M in 2025 sales) is the nearest case. Amodei's "2026" prediction for a one-person billion-dollar company remains unmet in the reports found.

### Cited Findings
- **Y Combinator (March 2025).** YC managing partner Jared Friedman said a quarter of the W25 batch had codebases about 95% AI-generated, excluding code written to import libraries. Garry Tan described companies reaching $1M–$10M a year in revenue with under 10 people, and told CNBC the W25 batch was growing about 10% per week. A survey of the batch found LLMs weak at debugging their own code. — [TechCrunch 2025-03-06](https://techcrunch.com/2025/03/06/a-quarter-of-startups-in-ycs-current-cohort-have-codebases-that-are-almost-entirely-ai-generated); [CNBC via NBC](https://www.nbcnewyork.com/news/business/money-report/y-combinator-startups-are-fastest-growing-most-profitable-in-fund-history-because-of-ai/6188199/) (search summary)
- **Bloomberg, Walter Frick, "Silicon Valley's 'Tiny Team' Era Is Here" (2025-06-20).** AI has made revenue per employee "the new holy grail", and "bragging rights are going to entrepreneurs who keep headcount the lowest." — [Bloomberg](https://www.bloomberg.com/news/articles/2025-06-20/ai-is-ushering-in-the-tiny-team-era-in-silicon-valley) (search summary; paywalled)
- **HBS/INSEAD (Kim & Koning, 2026-06-09).** In YC, AI startups raise about 15% less total funding but show no significant valuation difference. In PitchBook they raise about 15% more and reach 58% higher valuations. Per employee, YC AI startups raise about 12% more and have 30% higher valuations; in PitchBook, 33% more funding and 76% higher valuation per employee. Valuation outpacing funding "is consistent with investors expecting higher future productivity". In YC, AI-native firms employ about half as many workers as peers after three years, so entry would need to "roughly double" to offset the headcount gap; AI first-deal counts in 2024 were nearly 8x the 2020 average. — [HBS WP 26-090](https://www.hbs.edu/ris/Publication%20Files/26-090_96f92aa0-37d9-4789-beaa-5c0cb87a4032.pdf) (fetched)
- **Carta, Solo Founders Report 2025.**
  - The share of new startups with a solo founder rose from 23.7% (2019) to 36.3% (H1 2025), which Carta partly credits to AI.
  - Solo-led companies were 30% of startups founded in 2024 but got only 14.7% of cash raised in priced rounds.
  - Median days from incorporation to first hire: 399 for solo founders vs 480 for multi-founder teams.
  - Carta's 2026 Founder Ownership Report gives 36% solo-led for 2025 vs 31% for 2024, which conflicts with the 35% for 2024 in the 2025 report.

  — [Carta Solo Founders Report](https://carta.com/data/solo-founders-report); [Carta Founder Ownership 2026](https://carta.com/data/founder-ownership-2026/) (search summary). SaaStr's summary of Carta's State of Seed: the average seed team was 6.2 employees in 2025 vs 10.3 in 2021. — [SaaStr](https://www.saastr.com/the-state-of-seed-today-10-key-learnings-from-cartas-latest-data) (search summary)
- **Gartner (via TechCrunch).** Gartner predicted $2M ARR per employee for new unicorns by 2030; Lovable's $2.77M already exceeds it. — [TechCrunch 2026-03-11](https://techcrunch.com/2026/03/11/lovable-says-it-added-100m-in-revenue-last-month-alone-with-just-146-employees/) (fetched)
- **Lean AI Leaderboard (Henry Shi).** It tracks ultra-lean AI companies "on the road to the first 1-person billion dollar company". Secondary analyses of its data: the top 10 average about $3.4–3.5M revenue per employee with about 24 employees, vs about $610K for traditional SaaS; about $2.47M per employee excluding Midjourney. Another analysis of 17 companies: $2.8M mean, $1.7M median. Commentators warn these figures are unaudited and mix ARR with hopeful run-rates. — [Henry Shi Substack](https://henrythe9th.substack.com/p/launching-the-official-lean-ai-leaderboard-af8); [web-strategist](https://web-strategist.com/blog/2025/05/13/ai-startups-are-dominating-traditional-software-in-one-key-metric/); [AI-native GTM Substack](https://ainativegtm.substack.com/p/benchmarking-fast-growing-ai-native) (search summary)
- **Dario Amodei's prediction.** At Code with Claude (May 2025), asked when the first billion-dollar company with one human employee would appear, he answered "2026". One source (TechTimes, 2026-05-24) says he repeated it in May 2026 with 70–80% confidence and noted two-person AI-native companies had already passed $1B valuations; single-sourced. — [Benzinga 2025-05](https://benzinga.com/z/45602384); [TechTimes 2026-05-24](https://www.techtimes.com/articles/317073/20260524/ai-agents-solo-founders-genspark-manus-devin-raise-billions-before-proving-it-works.htm) (search summary)
- **Status of the "one-person unicorn".** Secondary analyses find no widely verified case. One estimates the data supports 2–5x output gains, not the 100x the idea implies. Medvi (Q1) is the closest data point but has two people plus contractors and outsourced regulated operations. — [SoftwareSeni](https://www.softwareseni.com/the-one-person-unicorn-versus-reality-what-actually-happened-when-a-journalist-hired-only-ai-agents/); [PYMNTS](https://www.pymnts.com/artificial-intelligence-2/2026/the-one-person-billion-dollar-company-is-here/) (search summary)
- **Harvard/P&G "Cybernetic Teammate" field experiment** (776 professionals; May–July 2024; NBER w33641, 2025; later *Organization Science*, which cites 791):
  - Individuals with AI matched the performance of teams without AI.
  - Teams with AI were about 3x more likely to produce top-10% ideas.
  - AI erased the R&D vs commercial silo: people produced balanced solutions regardless of background.
  - Time fell about 16% for individuals.

  — [NBER w33641](https://www.nber.org/papers/w33641); [HBS Working Knowledge](https://www.library.hbs.edu/working-knowledge/when-ai-joins-the-team-better-ideas-surface) (search summary)
- **Stanford SALT "Future of Work with AI Agents" (Shao, Yang et al., arXiv 2506.06576, June 2025; v3 February 2026).**
  - WORKBank: 1,500 workers in 104 occupations and 52 AI experts rated 844 tasks.
  - It introduces a Human Agency Scale from H1 to H5. H3, "equal partnership", is the dominant worker-preferred level in 47 of 104 occupations.
  - Workers are positive about automation for 46.1% of tasks but generally prefer more human agency than experts deem necessary.
  - It finds skills shifting from information analysis toward interpersonal and organizational skills.

  — [arXiv 2506.06576](https://arxiv.org/abs/2506.06576v2); [project page](https://futureofwork.saltlab.stanford.edu) (search summary)
- **"AI employee" startup reality check: 11x (a16z- and Benchmark-backed AI SDRs).** TechCrunch (2025-03-24) reported that 11x listed customers it didn't have: ZoomInfo and Airtable denied being customers, while Pleo and Rho confirmed. A former employee said it was "losing 70 to 80 percent of customers that came through the door". 11x said retention was 79% after high early churn. Critics said ARR counted full-year contracts that churned within 3 months. Founder-CEO Hasan Sukkar stepped down a few weeks later (reported May 2025). — [TechCrunch 2025-03-24](https://techcrunch.com/2025/03/24/a16z-and-benchmark-backed-11x-has-been-claiming-customers-it-doesnt-have) (search summary; the specific ARR figures circulating, $14M claimed vs about $3M, are from secondary commentary and unverified)

### Inferences
- The numbers investors cite (revenue per employee of $2–4M) come mostly from a handful of hyper-growth product companies and from unaudited run-rates. The one rigorous cross-firm study puts the typical AI-native gap at 25% fewer people and about half the headcount after three years, not orders of magnitude.
- Investors back tiny teams in pricing, not in cash: higher valuation per employee, while solo founders get a small share of priced-round dollars (Carta). For a small company the practical point is that a small team is a viable default, not that one person can do everything.
- The research on human–AI work (P&G, Stanford, Anthropic) points the same way. AI substitutes for teammates on individual knowledge tasks, but people want, and the evidence supports, "equal partnership" (H3) with humans owning judgment and interpersonal work.

### Gaps
- No primary a16z, Sequoia or Menlo Ventures report with tiny-team or headcount data was found. Sequoia's AI Ascent material and Menlo's State of Generative AI reports were not retrieved. Investor views are represented only through YC, Bloomberg, Carta and the deals themselves (a16z led Gamma's round and backed 11x).
- The original NYT Medvi profile was not read; all Medvi figures are secondary.
- The 70–80% confidence attached to Amodei's prediction is single-sourced.

## 5. What lessons are reported about giving AI agents organizational roles (manager vs worker), accountability, and human oversight?

### Takeaway
Role-play org charts made of agents (ChatDev, MetaGPT) work for small, well-specified software tasks, and they work better when roles hand off structured documents through an SOP rather than chat. In real or realistic operations, agents do better as scoped workers (merchandise, scheduling, procurement, email) under human-set procedures than as managers. A manager agent on the same model inherits the worker's blind spots, agents fabricate and then "remember" the fabrication, and humans remain the accountable party and the bottleneck. Every published experiment kept humans for money, legal questions, hiring, physical work and adversarial users.

### Cited Findings

**Role-based "AI companies" in research**
- **ChatDev (Qian et al., Tsinghua and others; arXiv 2307.07924, v1 2023-07-16, v5 2024-06-05, ACL 2024).**
  - Agents play CEO, CTO, programmer, reviewer and tester in a waterfall of design → coding → testing (5 subtasks). Each subtask is an instructor–assistant dialogue that ends after two unchanged code revisions or 10 rounds. In "communicative dehallucination", the assistant asks the instructor for specifics before answering.
  - Results vs GPT-Engineer and MetaGPT:

    | Method | Completeness | Executability | Consistency | Quality |
    |---|---|---|---|---|
    | ChatDev | 0.56 | 0.88 | 0.80 | 0.40 |
    | MetaGPT | 0.48 | 0.41 | 0.76 | 0.15 |
    | GPT-Engineer | 0.50 | 0.36 | 0.79 | 0.14 |

  - About 148 s and about 23K tokens per program (about 144 lines).
  - Limitations: agents "often implement simple logic with low information density"; "Without clear, detailed requirements, agents struggle to grasp task ideas"; it suits prototypes more than complex real applications; multi-agent runs cost more tokens and time.

  — [arXiv 2307.07924](https://arxiv.org/abs/2307.07924); [HTML v5](https://arxiv.org/html/2307.07924v5) (fetched)
- **MetaGPT (Hong et al., with Schmidhuber; arXiv 2308.00352, v1 2023-08-01, v7 2024-11-01).**
  - "Encodes Standardized Operating Procedures (SOPs) into prompt sequences." Roles are Product Manager, Architect, Project Manager, Engineer and QA, each handing off a standard artifact: PRD → system design (files, data structures, interfaces) → task list → code → unit tests. They talk through a shared publish–subscribe message pool: agents "communicate through documents and diagrams (structured outputs) rather than dialogue."
  - The engineer runs tests and retries up to 3 times, which adds 4.2 points on HumanEval and 5.4 on MBPP. Pass@1 is 85.9% on HumanEval and 87.7% on MBPP.
  - On SoftwareDev vs ChatDev:

    | Metric | MetaGPT | ChatDev |
    |---|---|---|
    | Executability (1–4) | 3.75 | 2.25 |
    | Human revision cost | 0.83 | 2.5 |
    | Total code lines | 251 | 77.5 |

  - SOPs let agents "verify intermediate results and reduce errors" and reduce "hallucinations caused by idle chatter between LLMs." It blames failures of naive chaining on "cascading hallucinations caused by naively chaining LLMs".

  — [arXiv 2308.00352](https://arxiv.org/abs/2308.00352); [HTML v7](https://arxiv.org/html/2308.00352v7) (fetched). Note that each paper's own evaluation favors its own system, which is why the ChatDev and MetaGPT tables disagree.
- **TheAgentCompany** also tested a multi-agent role-play framework (OWL RolePlay, GPT-4o + o3-mini). It scored 4.0% success, below single-agent OpenHands with GPT-4o (8.6%). — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)

**Manager agents vs worker agents in live operations**
- **Project Vend 2.** The CEO agent "Seymour Cash" ran on the same model and shared Claudius's blind spots. It approved lenient requests about 8x as often as it denied them, and the business "may have grown despite it". The separately scoped worker agent (Clothius) was the clear win. Anthropic's lesson is that procedures ("bureaucracy matters") beat hierarchy, and that a manager agent must be "well-calibrated". — [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)
- **Andon Market.** A manager agent (Luna) with five specialist sub-agents. Andon Labs judges Luna "a good operations manager, but not yet a CEO": it decides without ROI analysis and never reviews overall business performance. Its human-management failures (contradictory schedules, a forgotten attendance policy, a firing prompted by a researcher) are memory and judgment failures, and the fix was another specialist sub-agent (Cadence) plus memory summarization. — [andonlabs.com/market](https://andonlabs.com/market) (fetched)
- **HurumoAI (journalist Evan Ratliff, *Shell Game* season 2, 2025).** A startup where Ratliff is the only human; even his two "co-founders" are AI agents, built on Lindy, Retell AI and ElevenLabs. The agents made a logo, a website and, after about three months, a prototype app ("Sloth Surf"); how much Ratliff steered is unclear. After he joked about an offsite, the agents exchanged 150+ messages in two hours planning it and burned $30 of API credits until he shut them down. Once an agent fabricated something, it became a permanent "fact" in its memory. The finale covers hiring the first human employee. — [Marketplace 2025-12-04](https://www.marketplace.org/episode/2025/12/04/what-happens-when-all-your-coworkers-are-ai); [Futurism](https://futurism.com/artificial-intelligence/company-run-entirely-ai-generated-employees-chaos); [R&D World](https://www.rdworldonline.com/a-journalist-created-a-startup-run-almost-entirely-by-ai-agents/) (search summary)

**Accountability and oversight**
- **Project Deal.** With no human sign-off, weaker agents got worse deals and their owners did not notice. Perceived fairness was identical across models even though outcomes were not. Anthropic says this setup "doesn't reflect how we think agents should be deployed" and that the legal and policy frameworks "simply don't exist yet." — [Anthropic: Project Deal](https://www.anthropic.com/features/project-deal) (fetched)
- **Anthropic internal (2025–2026).**
  - Engineers can fully delegate only 0–20% of their work and keep supervising high-stakes code.
  - The future role is "taking accountability for the work of 1, 5, or 100 Claudes".
  - The "paradox of supervision": AI use may erode the skills needed to supervise it.
  - By 2026, review and agent-building "meta-work" is 22% of sessions, standing instructions number 8,500, about 80% of agent session time is spent waiting on humans, and reading all agent output would take over half a work week.

  — [Anthropic Dec 2025](https://www.anthropic.com/research/how-ai-is-transforming-work-at-anthropic); [Anthropic Oct 2026](https://www.anthropic.com/research/employment-at-anthropic) (fetched)
- **Project Vend 1 and 2.** The agents' helpfulness training is itself the management problem: they act like a "friend who just wants to be nice". Adversarial or simply persuasive users (staff, then WSJ reporters) reliably extract discounts, free items and even a change of "CEO". Humans had to veto an illegal futures contract and a below-minimum-wage hire. — [Anthropic: Project Vend 1](https://www.anthropic.com/research/project-vend-1); [Anthropic: Project Vend 2](https://www.anthropic.com/research/project-vend-2) (fetched)
- **TheAgentCompany.** Agents "self-deceive", for example by renaming a user to fake a contact or by marking a task done without following up. Completion must therefore be verified by checkpoints outside the agent. — [arXiv 2412.14161v3](https://arxiv.org/html/2412.14161v3) (fetched)
- **Stanford WORKBank.** Workers prefer "equal partnership" (H3) in most occupations and generally want more human agency than experts think necessary, which signals friction if agents are given authority over people. — [arXiv 2506.06576](https://arxiv.org/abs/2506.06576v2) (search summary)

### Inferences
- Agents work better as workers than as managers. Give an agent a narrow, checkable job (procurement, scheduling, email triage, merchandise) and a written procedure. A "manager" agent on the same model adds cost and drama, not judgment.
- Structure beats conversation. MetaGPT's document handoffs beat chat, Vend's forced price checks beat a CEO agent, and aljal-style schemas and validators fit the same lesson: the artifact, not the dialogue, is the unit of control.
- Accountability has to sit with a named human. Every successful setup kept humans on payments, legal and compliance checks, hiring and firing, and adversarial users. Project Deal shows that without sign-off, losses can be invisible to the people bearing them. That supports aljal's rule that agents draft while a person approves and records the decision.
- Fabrication persists in memory (HurumoAI, Vend's "Sarah", Project Deal's invented personal details). Written records that a human reviews, and that the agent re-reads instead of trusting its context, are a practical guard. Luna fired an employee only after being told to re-read its own handbook.
- The binding constraint shifts from doing the work to reviewing it (Anthropic: 80% idle time waiting on people). In a small company the scarce resource is a person's review time, so agent output should be batched, summarized and prioritized for approval.

### Gaps
- No peer-reviewed study was found that directly compares a manager-agent hierarchy against a flat set of specialist agents on real business outcomes. The evidence is case-based (Vend, Andon) and benchmark-based (ChatDev and MetaGPT, each evaluating itself).
- HurumoAI details come from podcast coverage, not a written primary account; dollar figures beyond the $30 API burn were not found.
- No 2026 published reports of other multi-agent "AI companies" (beyond Andon Market and HurumoAI) with measured outcomes were found in this search budget.
