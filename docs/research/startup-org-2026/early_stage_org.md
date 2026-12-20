# Early-stage startup org design (2 to 50 people, pre-seed to Series B)

Scope note: notes collected 2026-12-21. Sources are dated where the page showed a date. "Fetched" means the page itself was read; "(search summary)" means the claim comes from a search-result summary of that page and was not read in full, so the report writer should treat its wording as approximate.

## 1. What do YC, First Round, a16z, Sequoia, Elad Gil, Lenny's and similar recommend about first hires and early structure?

### Takeaway
The 2023-2026 consensus is to hire late: only when a specific function is visibly breaking. Keep the org flat and functional, with the founder as general manager. Hire leaders for the next 12-18 months, not for the company you hope to become. Founders should stay close to the details ("founder mode") instead of running the company through direct reports as black boxes.

### Cited Findings
- **YC (Gustaf Alströmer, YC partner and ex-Airbnb product lead, Office Hours podcast, reported 2025-10-22).** The right time to hire is when the company is so busy that founders can't fit candidate interviews into their calendar. He calls this the "breaking point". Early signs are "a specific thing in the company that's breaking or about to break" (engineering, sales, onboarding). He says "Head count is no longer the hot success indicator" and "Hiring is not a success metric at all". Hiring takes about three months. — [AOL / Business Insider, 2025-10-22](https://www.aol.com/articles/startups-only-hires-things-start-062415325.html)
- Same piece: many YC startups now say they want to be a "billion-dollar company with 10 people". In May 2025 Business Insider counted at least 12 AI startups valued above $1B with 50 or fewer people. Shopify's Tobi Lütke (April 2025 memo) required teams to show AI can't do the work before they ask for headcount. — [AOL / Business Insider, 2025-10-22](https://www.aol.com/articles/startups-only-hires-things-start-062415325.html)
- **YC Startup Library (search summary, secondary aggregator):** wait longer than feels comfortable to make first hires; hire generalists with "high slope, low ego" who are comfortable with ambiguity; for the first engineer, use the personal network and personalized outreach before job posts. An aggregator also says Airbnb took about 18 months to hire its first non-founder employee and wrote down its values first. — [echai.ventures summary of YC library](https://echai.ventures/startingup/first-hires/when-should-i-make-my-first-hire). Not verified against the primary YC pages.
- **Paul Graham, "Founder Mode" (September 2024).** There are "two different ways to run a company: founder mode and manager mode". Manager mode treats parts of the org chart as "black boxes", following the advice to "hire good people and give them room to do their jobs". Brian Chesky followed that advice at Airbnb and "the results were disastrous". Graham predicts skip-level meetings will become "the norm instead of a practice so unusual that there's a name for it". He cites Steve Jobs's annual retreat for the 100 people he considered most important, who "were not the 100 people highest on the org chart". He gives no headcount threshold: founders "can't keep running a 2000 person company the way they ran it when it had 20". His caveat (footnote): "Founders who are unable to delegate even things they should will use founder mode as the excuse." — [paulgraham.com/foundermode.html](https://paulgraham.com/foundermode.html) (fetched)
- **Elad Gil, High Growth Handbook (Stripe Atlas edition; no article date shown).** "If you are growing fast, you have a different company every 6–12 months", so "Don't try to find the 'long-term' solution". Hire executives for the next 12-18 months: "you do not need a VP of engineering who has run a 10,000-person organization when you only have 20 engineers". "Reporting chains are ultimately about decision making", so "you want people who are likely to disagree to eventually report in to a single tiebreaker" (e.g. product and engineering). Executive bandwidth can matter more than tidy reporting lines: Alex Macgillivray at Twitter ran several unrelated functions as GC, and they moved to new executives as those were hired. — [Stripe Atlas: Organizations and hypergrowth](https://stripe.com/guides/atlas/organizations-and-hypergrowth) (fetched)
- **Elad Gil (search summary):** even at about 30 people you need "a handful of managers", or the founder stays involved in every conflict and decision. He hired a COO within Color's first dozen people. He rejects the generic advice that a founder must run every function before hiring someone to run it. He suggests hiring someone who has led a 50-100 person team to scale the org over the next 12-18 months. — [growth.eladgil.com "Organizational growth is all about pragmatism"](https://growth.eladgil.com/?p=499); [blog.eladgil.com "Hiring executives & bad advice"](https://blog.eladgil.com/p/hiring-executives-bad-advice)
- **Lenny's Newsletter (search summary, free preview only):** "In the early stages, companies almost always adopt the functional model", and the founder effectively plays the general manager (GM) role, because GMs own a P&L. — [Lenny's: General management, functional, and hybrid models](https://www.lennysnewsletter.com/p/general-management-functional-and). "Hiring your early team" (B2B series part 6, 2023-10-03) is paywalled and was not read. — [Lenny's: Hiring your early team](https://www.lennysnewsletter.com/p/hiring-your-early-team-b2b)
- **a16z on leader timing (search summary).** Build sales only once you see demand: "better to be a bit late than overbuild too early". Hiring a CRO before product and marketing leaders are in place can give sales too big a voice and push product into short-term decisions. Conversely, startups often hire an engineering manager too late. — [a16z: Hire a Head of Sales](https://a16z.com/hire-a-head-of-sales/); [a16z: Hiring a CRO](https://a16z.com/hiring-a-chief-revenue-officer/); [a16z: Hire a VP of Engineering](https://a16z.com/hire-a-vp-of-engineering/)
- **a16z, "Scaling Your Technical Org" (Horn, Hubbard, Zucker, Rosenthal, 2023-06-14).** The core choice is whether to "structure around your product units or your functions". Product units "can make decisions and build quickly" but need a senior integrator. Functional teams build specialized knowledge, but "it can be very difficult to make progress because those teams need to get buy-in from various leaders". Combining product and engineering into one CPTO role is a trend, but the role is hard to fill. — [a16z](https://a16z.com/2023/06/14/scaling-your-technical-org/) (fetched)
- **a16z, executive hiring (search summary), quoting Ben Horowitz:** "the first rule of organizational design is that all organizational designs are bad". — [a16z: First principles of executive hiring, 2023-06-14](https://a16z.com/the-first-principles-of-executive-hiring/)
- **Molly Graham (search summary, paywalled Substack):** an early executive hire is a bet, because every leader brings biases about what to focus on and who to hire. Decide which functions the company must excel at first, then hire leaders in that order. — [mollyg.substack.com: Startup org design power centers](https://mollyg.substack.com/p/startup-org-design-power-centers)

### Inferences
- The sources agree on a sequence. Founders do everything; the first hires are generalist builders, hired only at a visible bottleneck. Functional leads come when a function is breaking. Executives come later, hired for the next 12-18 months. Engineering leadership is the one function where a16z warns of hiring too late rather than too early.
- "Founder mode" does not argue against hiring managers. It argues against the founder detaching: skip-levels, direct contact with key people below the top of the org chart, and staying in the details. Graham himself warns it is not an excuse to avoid delegating.
- Since 2024-2025 the AI-efficiency framing ("10-person billion-dollar company", Shopify's AI-before-headcount rule) has made "hire late" stronger. Headcount is now treated as a cost, not a status signal.

### Gaps
- No Sequoia article on early org structure or first hires was retrieved (not searched for lack of budget). Sequoia's views are not represented.
- No primary YC Startup Library page on first hires was read. The "high slope, low ego" and Airbnb 18-month claims come from a secondary aggregator.
- Founder division of labor (CEO vs CTO split): no source gave a concrete split beyond Gil's tiebreaker principle, Gil's early COO at Color, and a16z's note on the CPTO trend. Not answered with primary detail.
- Early-org posts from Stripe, Figma, Notion and Airbnb (other than the Chesky anecdote) were not retrieved.

## 2. At what headcount do startups introduce team leads, a leadership meeting, or functional departments? What breaks first?

### Takeaway
Published breakpoints cluster around these sizes:
- About 8-10 people: the first lead emerges.
- About 15-25 people: the flat structure stops working and named functional leads appear.
- About 25-60 people: function heads own budget and headcount.
- About 60 people: a second management layer becomes necessary.

What breaks first is communication: founders become the bottleneck for every problem and decision.

### Cited Findings
- **Tomasz Tunguz, "Breaking points of management" (2015-10-25):** "At about 8 people, a leader must emerge to shepherd the growing team." "Somewhere around 60 employees, the company must add another management layer", and another at "a few hundred". The symptoms are communication breakdown, uncoordinated cross-team efforts and frustrated employees. Thumbtack CEO Marco Zappacosta: "As CEO, I changed from a contributor, to a manager, to a manager of managers, to a manager of manager of managers." — [tomtunguz.com](https://tomtunguz.com/breaking-points-of-management/index.md) (fetched)
- **CRV, "Startup Org Structure: Models, Stages and Decision Rights" (2026-09-08, no author):**
  - Stage bands:
    - Pre-seed, 2-10 people: founders lead with no management layer and fluid roles.
    - Seed, 10-25 people: "the most mismanaged band"; functional clusters with named leads, who are still individual contributors most of the week.
    - Series A, 25-60 people: function heads own headcount, budget and metrics, and the founder moves toward strategy.
    - Series B, 60-150 people: function heads' reports are managers themselves, so a second management layer becomes normal.
  - A flat structure fits up to about 15-20 people.
  - The first management layer usually means promoting one or two internal leads.
  - The signal to add one is founders hearing about every problem first.

  — [CRV](https://www.crv.com/content/startup-org-structure) (fetched)
- CRV cites Carta (H2 2025 startup compensation data) for the claim that the median seed company now runs on four employees. CRV does not describe Carta's method. — [CRV](https://www.crv.com/content/startup-org-structure), citing [Carta](https://carta.com/data/startup-compensation-h2-2025)
- **Molly Graham, "Give Away Your Legos" (First Round Review, 2015-09-09):** "the true chaos of scaling" mostly happens between 30 and 750 people. At 30-50 people communication gets harder and "everything starts to get really hard", and the CEO feels it most. Her remedy is to write down the mission, values and philosophies. At 50-200: "The first 100 people you hire will define the next 200." At 200-750 habits become entrenched. Above 750 people identify with their team more than the company and politics appear. Early employees should "give away your job every couple months": at Quip her role shifted every three months, at Facebook every three to six months. "Adding people doesn't mean there's less work for the people that are already there." — [First Round Review](https://review.firstround.com/give-away-your-legos-and-other-commandments-for-scaling-startups/) (fetched)
- **Elad Gil:** hypergrowth means the team doubles every 6-12 months, e.g. from about 20 to about 300 people in two years. Company-wide reorgs become rarer at around 500-1,000 people. Before that, expect frequent reorgs below the executive level as each function ramps. — [Stripe Atlas: Organizations and hypergrowth](https://stripe.com/guides/atlas/organizations-and-hypergrowth) (fetched)
- **Linear (Nan Yu, Head of Product, First Round Review, 2024-08-07):** two big strategic planning moments a year, and the near-term roadmap is re-evaluated every 3-4 weeks. Yu advises restructuring gradually instead of committing to a structure up front. — [First Round Review](https://review.firstround.com/make-an-org-chart-you-want-to-ship-advice-from-linear-on-how-heirloom-tomatoes-should-inspire-team-design/) (fetched)

### Inferences
- Combining Tunguz (8, 60) with CRV (10, 25, 60, 150) gives these approximate thresholds:
  - First lead at about 8-10 people.
  - Named functional leads at about 15-25 people (where flat stops working).
  - Real function heads owning budget at about 25-60 people.
  - A manager-of-managers layer at about 60 people and beyond.
- Graham's "30-50 everything gets hard" matches the end of the flat stage.
- None of the sources sets a headcount for starting a formal leadership or staff meeting. It is implied once function heads exist (CRV's Series A band, 25-60 people).
- What breaks first, in every source: information flow and decision throughput through the founder. Signs include founders hearing about every problem (CRV), communication breakdown and uncoordinated cross-team work (Tunguz), and the CEO feeling the 30-50 crunch most (Graham).

### Gaps
- No source found gives a specific headcount for starting a weekly leadership or staff meeting.
- The Tunguz breakpoints come from interviews (2015) and are not a dataset. The CRV bands are prescriptive and not empirically derived. No quantitative study of breakpoints was found.

## 3. What spans of control and team sizes are recommended, and what evidence supports them?

### Takeaway
The commonly cited manager span is about 5-8 direct reports (median about 7 in Tunguz's Google data; median 5-6 in a 2025 Gallup survey). The commonly cited working team is 2-8 people (Amazon's "two-pizza" team; PostHog uses 2-6). Practitioners like Linear argue these are context-bound heuristics, not laws.

### Cited Findings
- **Tunguz:** "Most companies design teams with a span of control of 7". His median at Google was "roughly 7". He cites Henri Fayol's coal-mine data and the Graicunas formula, Relationships = n(2^(n-1) + n − 1): 6 relationships for 2 reports, 490 for 7, and 5,210 for 10. — [Tunguz, Breaking points of management, 2015](https://tomtunguz.com/breaking-points-of-management/index.md) (fetched)
- **Tunguz (search summary):** "Most managers work well with 6-7 reports". A span of 16 would take Monday and Tuesday in one-on-ones alone. — [Tunguz, span of control](https://tomtunguz.com/span-of-control/index.md)
- **Tunguz (search summary, 2022 post):** raising span from 3 to 8 lifts the share of individual contributors from 69% to 88% of staff. — [Tunguz](https://tomtunguz.com/categories/management)
- **Gallup 2025, via CRV:** in a survey of nearly 9,000 managers, "the median team came in at five to six". A player-coach founder belongs at the low end. CRV calls a founder with 15 direct reports in a 30-person company a problem. — [CRV, 2026-09-08](https://www.crv.com/content/startup-org-structure). The primary Gallup report was not read.
- **PostHog, "The magic of small engineering teams" (James Temperton, 2024-07-03):** "Two to six people is ideal"; anything bigger becomes "a department, which is what we're trying to avoid". These are "effectively one-pizza teams", versus Amazon's two-pizza idea. At the time PostHog had 47 people in 15 small teams across ten countries. — [PostHog](https://posthog.com/newsletter/small-teams.md) (fetched)
- **Linear (Nan Yu, 2024-08-07):** project teams are "usually a designer and 2-3 engineers", given a mission and re-absorbed when done. Yu rejects fixed team-size rules: the "five to eight" heuristic "came from a specific context", and teams should not be sized from a book or blog post. Instead, over-provision the most differentiated, fastest-changing area. — [First Round Review](https://review.firstround.com/make-an-org-chart-you-want-to-ship-advice-from-linear-on-how-heirloom-tomatoes-should-inspire-team-design/) (fetched)
- **AI-era reframing, Tunguz (search summary):**
  - March 2026 post: a traditional 150-person org has about 11,175 possible communication channels, against 435 for a 30-person AI-enabled team with similar output, a 96% reduction. The question shifts from "how many people can one manager oversee?" to "how many AI agents can one human orchestrate?"
  - September 2025 post ("The Post-AI Org Chart"): one model has player-coach managers, which roughly halves span of control. Classic span models still apply "when trust & rapport are paramount".

  — [Tunguz, management category](https://tomtunguz.com/categories/management); [Tunguz, pyramids to cylinders](https://tomtunguz.com/pyramids-to-cylinders/)

### Inferences
- For a startup of 2 to 50 people, the numbers converge: a working team of 2-6 builders, and a lead or manager with about 5-7 reports, fewer if the lead is a player-coach doing IC work.
- At these sizes the main span problem is the founder's span, not middle managers'. A CEO with 10-15 direct reports at 25-30 people is the documented warning sign (CRV).
- The evidence is mostly heuristic: Graicunas' combinatorics, Fayol's historical data, Google's internal median and a Gallup survey median. None of it ties a given span to startup outcomes.

### Gaps
- No primary Amazon source on two-pizza teams was fetched. PostHog links AWS documentation for it.
- The Gallup 2025 span data was seen only through CRV. The Tunguz AI-era figures come from search summaries.
- No controlled evidence was found linking span or team size to startup performance.

## 4. What are documented anti-patterns?

### Takeaway
The anti-patterns come up again and again:
- Scaling headcount before product-market fit (the most cited cause of failure).
- Hiring senior executives before the function exists.
- Copying big-company structures such as Spotify squads or symmetric org charts.
- Narrow teams that overbuild.
- Mandated PM ratios.
- Titles without decision rights.
- A founder with too many direct reports.
- Founders hiding behind "founder mode" to avoid delegating.

### Cited Findings
- **Premature scaling (Startup Genome, 2011).** The widely cited figure is that 74% of high-growth internet startups fail from premature scaling, based on data from 3,200+ startups. Startup Genome's example is a web startup that scales its team to 30-40 people before it has any customers. Brad Feld: hiring any substantive number of sales or marketing people before customer adoption is premature scaling. Many later articles say 70%, describing a different statistic, so the figures are often blurred. — [Startup Genome: Premature Scaling, a deep dive](https://startupgenome.com/insights/premature-scaling-a-deep-dive); [TechCrunch, 2011-09-01](https://techcrunch.com/2011/09/01/a-deeper-look-at-blackboxs-data-on-startup-failure-and-its-top-cause-premature-scaling-infographic) (search summary; the exact denominator of the 74% was not verified)
- **CRV's list of mistakes (2026-09-08):**
  - Hiring a senior leader before the function exists, e.g. a VP of Sales with no team or pipeline.
  - Titles without decision authority.
  - Adding a matrix before it is needed.
  - Building the chart around people, not the work.
  - Reorganizing without naming the problem it solves.
  - A founder with 15 direct reports in a 30-person company.
  - Pods in a single-product company, which duplicate roles.

  Its remedies: map the recurring work before assigning titles, give each recurring outcome one owner, use RAPID to separate input from the decision, write escalation rules, and use "Lead"/"Head" titles to leave room for later hires. — [CRV](https://www.crv.com/content/startup-org-structure) (fetched)
- **Linear / Nan Yu (2024-08-07):**
  - Copying Spotify's squad model, since startups "have almost nothing in common with Spotify".
  - Symmetric org charts ("A nice, perfectly symmetrical org chart should raise your suspicion").
  - Splitting into small teams with mutually exclusive scopes.
  - Unfocused mandates that produce "five to eight different products that are vaguely related".
  - Dedicated teams for low-value work, e.g. an overbuilt internal-tools team while the core product starves. For low-priority work, "the default number of people working on it should round to zero".
  - Mandated PM ratios: one fintech hired a PM for every four-person engineering team, which slowed decisions and left engineers without domain knowledge.
  - Ambitious people put "in a little box" who "are going to overbuild".

  — [First Round Review](https://review.firstround.com/make-an-org-chart-you-want-to-ship-advice-from-linear-on-how-heirloom-tomatoes-should-inspire-team-design/) (fetched)
- **Elad Gil:** over-hiring executives for a future scale makes them ineffective at the current scale ("you do not need a VP of engineering who has run a 10,000-person organization when you only have 20 engineers"). On reorgs: "Re-orgs should never be open conversations with the whole company"; "Announce and implement the re-org soup-to-nuts in 24 hours"; "You should never drag out a re-org or pre-announce it"; "Know where ~100% of people are going." — [Stripe Atlas](https://stripe.com/guides/atlas/organizations-and-hypergrowth) (fetched)
- **a16z:** hiring a CRO before product and marketing leaders lets sales dominate product decisions. Overbuilding sales before demand is worse than being slightly late. A functional structure without cross-team buy-in slows progress. (Search summary, plus the fetched "Scaling your technical org".) — [a16z: Hiring a CRO](https://a16z.com/hiring-a-chief-revenue-officer/); [a16z: Scaling your technical org](https://a16z.com/2023/06/14/scaling-your-technical-org/)
- **Paul Graham:** the manager-mode anti-pattern is treating parts of the org as black boxes and running the company only through direct reports. The opposite misuse is founders using founder mode as an excuse not to delegate. — [paulgraham.com](https://paulgraham.com/foundermode.html) (fetched)
- **YC / Alströmer (2025):** treating headcount growth as company growth, and hiring on "wishful thinking" instead of a real breaking point. — [AOL / Business Insider](https://www.aol.com/articles/startups-only-hires-things-start-062415325.html) (fetched)
- **Molly Graham (2015):** early employees cling to their old scope ("grab back the pieces") when new people join. Weak performers are not let go quickly in the 50-200 stage. — [First Round Review](https://review.firstround.com/give-away-your-legos-and-other-commandments-for-scaling-startups/) (fetched)

### Inferences
- For a small product startup, the anti-patterns that matter most are hiring ahead of product-market fit, hiring a senior leader into an empty function, and fragmenting a small team into many narrow teams or symmetric pods. Shared or unowned areas create diffuse ownership, so "one owner per recurring outcome" (CRV) and a feature-ownership list (PostHog) are the documented fixes.

### Gaps
- "Too many teams per person" (one person spread across several teams) was not addressed directly by any source, beyond PostHog's rule that each person belongs to exactly one team.
- The primary Startup Genome report text was not read.

## 5. What minimal set of roles does a small product startup need, and how are they grouped?

### Takeaway
No source gives a canonical minimal role list. The practitioner examples point to the same shape: a large core product and engineering group (designer plus engineers in project pods, led by an engineer or a product lead), plus small "non-product" functions of fewer than 10 people each (marketing/growth, sales, people/talent and ops, support split out of customer success). All of it runs as a functional model, with the founder as general manager.

### Cited Findings
- **Linear (2024-08-07):** the org is deliberately asymmetric. The "core" product function is more than 50% of staff and covers the whole product surface, over-provisioned to absorb technical debt. There are narrow dedicated teams for native mobile, the website and infrastructure. Non-product teams (marketing, sales, talent, etc.) each have fewer than 10 people. Linear has two PMs, including Nan Yu, the Head of Product. Project teams are "a designer and 2-3 engineers". — [First Round Review](https://review.firstround.com/make-an-org-chart-you-want-to-ship-advice-from-linear-on-how-heirloom-tomatoes-should-inspire-team-design/) (fetched)
- **PostHog (2024-07-03, 47 people, 15 teams):**
  - Most teams own one product (data warehouse, replay, pipeline, product analytics). Others cover people and operations, marketing and growth.
  - Support was split out of customer success.
  - Each team has one lead. "Because we're engineering-led, product teams are always led by an engineer."
  - "Team leaders do not automatically equal managers": managers handle reports' happiness, context, onboarding and performance, while leads own product outcomes.
  - Each person belongs to exactly one team.
  - Teams own release decisions, bugs, metrics and customer conversations for their area.
  - Each team runs a weekly retrospective and sprint, and sets quarterly goals that leadership reviews.

  — [PostHog](https://posthog.com/newsletter/small-teams.md) (fetched)
- **a16z (2023):** in the early stages most companies have an operations-focused engineering leader "primarily focused on understanding what to build, how to build it, and how to ship it". Combined product and engineering leadership (CPTO) is a trend. — [a16z: First principles of executive hiring](https://a16z.com/the-first-principles-of-executive-hiring/) (search summary); [a16z: Scaling your technical org](https://a16z.com/2023/06/14/scaling-your-technical-org/) (fetched)
- **Lenny's (preview):** early-stage companies "almost always adopt the functional model", with the founder as GM. — [Lenny's](https://www.lennysnewsletter.com/p/general-management-functional-and)
- **CRV (2026):** at seed (10-25 people), use functional clusters with named leads who are mostly still ICs. Pods duplicate roles in a single-product company. — [CRV](https://www.crv.com/content/startup-org-structure) (fetched)
- **Elad Gil:** functions can be grouped by executive bandwidth rather than textbook fit, then handed to new executives as they arrive (Twitter GC example). — [Stripe Atlas](https://stripe.com/guides/atlas/organizations-and-hypergrowth) (fetched)
- **Conway's law, stated by practitioners:** "You will ship your org chart" / "your product will be a mirror of your teams" (Nan Yu, Linear). a16z repeats that "your company 'ships its org chart.'" — [First Round Review](https://review.firstround.com/make-an-org-chart-you-want-to-ship-advice-from-linear-on-how-heirloom-tomatoes-should-inspire-team-design/); [a16z](https://a16z.com/2023/06/14/scaling-your-technical-org/)

### Inferences
- A defensible minimal set for a product startup of 10-50 people, drawn from the Linear, PostHog and CRV examples:
  - Product and engineering, including design: the majority of staff, in 2-6 person pods led by an engineer or product lead.
  - Growth/marketing.
  - Sales, only once demand is visible (a16z).
  - Customer support or success.
  - People/ops/finance, often one small team.
- These sit as functional clusters reporting to the founders. Product and engineering report to a single tiebreaker (Gil).
- PMs are added sparingly: Linear has two at its scale, and Linear warns against mandated PM-per-team ratios.
- This is a synthesis of examples, not a rule any single source states.

### Gaps
- No source gives an explicit, ranked "minimal roles" list or the order of the first 10 hires by function. A First Round-derived claim that hires 8-10 are the first manager-track seats appeared only in a third-party playbook and could not be verified ([knowledgelib.io](https://knowledgelib.io/business/startup-scaling/hiring-scale-up-playbook/2026.md)), so it is excluded as a finding.
- Linear's total headcount and manager ratio were not stated in the article.
- Bloomberg's "Built to Stay Small: Inside the Org Charts of AI-Native Startups" (2025-05-08) looks directly relevant but is paywalled and was not read ([Bloomberg](https://www.bloomberg.com/news/articles/2025-05-08/org-charts-of-ai-startups-are-built-to-stay-small-flexible)).
