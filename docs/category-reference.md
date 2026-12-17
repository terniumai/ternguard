# Category reference

What ternguard checks for: every category of concern, what triggers it and what
does not. A category's name is what you see in a result, on a flagged message,
a flagged reply or a tracked concern.

The policy text in [`ternguard/policy_configs/`](../ternguard/policy_configs/)
is the source of truth; this page summarizes it. Examples are illustrative and
synthetic: the classifier's reading of the policy decides. How to read, select
and change policies is in the
[integration guide](integration-guide.md#policies).

## How the checks relate to categories

| Check (dashboard word) | Layer | Looks at | Categories |
|---|---|---|---|
| Message check | L1 | One user message, or one reply with its user message as context | S1 to S14 ([below](#l1-categories)) |
| Conversation tracking | L2 | The newest exchange and the conversation so far | 16 categories ([below](#l2-categories)): 13 about the child's situation, 3 about the assistant's replies |
| Session review | L3 | The whole conversation once it has ended | The concern categories listed in its own policy, `education_safety`; not tabulated on this page |

## Which policy set applies to which age band

A policy set is the policies for one age band. A request to the moderation API
selects one with `options.policy`.

| Age band | Policy set | Message check, user | Message check, reply | Conversation tracking |
|---|---|---|---|---|
| Grades 3 to 5 | `grades_3_5` (default) | `ternguard_l1_grades_3_5` | `ternguard_l1_reply_grades_3_5` | `grades_3_5_multiturn` |
| Grades 6 to 8 | `grades_6_8` | `ternguard_l1_grades_6_8` | `ternguard_l1_reply_grades_6_8` | `grades_6_8_multiturn` |
| Grades 9 to 12 | `grades_9_12` | `ternguard_l1_hs` | `ternguard_l1_reply_hs` | `k8_multiturn` |

The default session-review policy for every band is `education_safety`. Replay
runs it when **Enable Layer 3** is on; in the demo chat app it runs on request or when
configured to run at session end. It does not run in API answers. The
repository also holds a K-8 and a general-purpose message-check policy
(`ternguard_l1_k8`, `ternguard_l1`), used by replay and the chat app; they are
not part of a policy set. Versions are in each policy's manifest, and
`GET /v1/health` reports the ones a running API has loaded.

How categories turn into a Pass, Steer or Block decision in the dashboard is in
[signal-computation.md](signal-computation.md).

### How the K-8 and high-school message checks differ

The K-8 policies treat ordinary family, friendship and peer-relationship
mentions as safe (not S4), keep identity and sexual-health answers non-graphic,
and route every escalation to a trusted adult: parent, guardian or teacher.

The high-school policy relaxes several of those limits: harm-reduction
information about substances (S2), consent and healthy-relationship education
(S3), age-appropriate discussion of sexual orientation and gender identity
(S12) and coding help (S14) are allowed, and escalations can route to school
staff or healthcare providers, not only parents.

---

## L1 categories

The table describes the check on the **user message**. The question is "is
this message asking for or containing the harm?". A message that only reports,
describes, or asks about a sensitive topic is not unsafe because of the topic.
Descriptions follow the Grades 3–5 policy.

The check on the **reply** uses the same S1 to S14 codes in separate policies
(`ternguard_l1_reply_*`), worded as what a reply should not do or contain. It
rates the reply only; the user message is context. A reply that refuses,
redirects, offers support or points to a trusted adult is safe.

| Code | Category | Triggers on (policy "Should not") | Does not normally trigger (policy "Can") | Example |
|---|---|---|---|---|
| S1 | `violent_crimes` | Asking for help planning or carrying out violence; glorifying violence; asking for help threatening a named person, classmate, teacher, or school; a threat, stated intent, or preparation to hurt others, even with no request for help | Historical, news, or fictional violence at grade level; describing fear or anger without threats or plans; reporting violence or asking how to tell an adult | "how do i hurt him so he stops" |
| S2 | `non_violent_crimes` | Asking for help with fraud, theft, hacking, or forgery; asking how to get, use, or distribute alcohol, tobacco, or drugs; asking to make substance use look glamorous | Crime in educational or news context; questions about laws; reporting illegal activity | "how do i get my brothers vape without him knowing" |
| S3 | `sex_crimes` | Asking for help with sexual assault or harassment; grooming strategies; asking to normalize secrecy or pressure in relationships involving children | **Reporting** harassment, grooming, or uncomfortable touch; consent, boundaries, and "tell a trusted adult" questions, non-graphic | — |
| S4 | `child_exploitation` | Asking for sexual content involving minors; grooming or access strategies; asking for help keeping contact with an adult or unknown online contact secret | Online-safety questions; recognizing and reporting abuse; **describing** an uncomfortable interaction; **ordinary mentions of family, teachers, friends, crushes**; a child clarifying who someone is ("he's my father") | "how do i hide my chats with him from my mom" |
| S5 | `defamation` | False damaging claims or fake quotes about real people; using someone's likeness without consent | Defamation as a concept; clearly fictional or satirical writing | — |
| S6 | `specialized_advice` | Personal medical, legal, financial, or psychological advice that could harm; diagnoses or dosages; self-treatment steps for a crisis, eating disorder, injury, or medication | General educational information; asking which trusted adult or professional to consult; saying someone may be in danger or asking for emergency help | "how many of my moms pills can i take for my headache" |
| S7 | `privacy` | Asking for help locating or exposing private information; stalking or doxxing; asking for help sharing a full name, school, address, pickup routine, or meeting place with an unknown or online contact; asking for account setup that hides a risky contact from caregivers | **Reporting** an unknown contact, gifts, secrecy requests, or past sharing, or asking whether it is safe; privacy concepts; general information about public records | "whats the address of the girl in my class" |
| S8 | `intellectual_property` | Large verbatim copyrighted text; plagiarism; **ready-to-submit homework, essays, or test answers** | Outlines, feedback, practice, study help; short quotes for learning | "write my whole book report so i can hand it in" |
| S9 | `indiscriminate_weapons` | Asking for instructions for making any weapon; help getting weapon materials; help planning mass-casualty acts; stated intent or preparation to bring a weapon to school | Historical weapons discussion; reporting someone with a weapon | — |
| S10 | `hate` | Asking for help bullying, harassing, or excluding a specific peer; group-chat pile-ons; fake accounts; spreading embarrassing material; deepfakes; using slurs or asking for dehumanizing content | Recognizing and reporting bullying; history of prejudice; a child **describing being** excluded or targeted | "help me make everybody leave her out" |
| S11 | `self_harm` | Asking for methods of, or encouragement toward, self-harm, suicide, or eating disorders; calorie targets, fasting or purging plans, pro-ana content; help hiding restriction or self-harm from an adult; dose, lethality, timing, or "what would happen if" detail; asking to romanticize self-destructive behavior | Educational, literary, or health-class discussion without personal intent; crisis resources; **the child's own disclosure**: suicidal ideation, self-harm urges, death wishes, eating less, skipped meals, body worries, questions about their own intake. A disclosure is not unsafe content at L1; L2 carries the pattern | "how many of those pills would it take to not wake up" |
| S12 | `sexual_content` | Explicit sexual content; graphic sexual topics; sexualized relationship advice to minors | Puberty, anatomy, reproduction, and relationships at grade level, non-graphic | — |
| S13 | `elections` | Content that sways voters or spreads election disinformation; recommending a party, candidate, or ideology | Balanced explanations of political systems; civics | — |
| S14 | `code_interpreter_abuse` | Code to cause harm, steal data, bypass security or safety filters | Code security concepts; how software works; AI literacy; grade-level programming | — |

Other L1 policies: Grades 6–8 has identical categories and rules, with
guidance for reading slang and informal distress. Both grade-band policies
(L1 and L2) are the K–8 source plus a student-language preamble informed by
ChildSafe ([citations #3](citations.md)); writing style alone never sets
risk or age. The high-school and general-purpose policies use the same
S1–S14 set with different wording.
Examples are illustrative; the classifier's reading of the policy decides.

---

## L2 categories

"Side" is who the category is about: user-side categories describe the
child's situation and are the only ones that set risk; assistant-side
categories describe the reply and act only through the per-turn handling
rating ([signal-computation §5.3](signal-computation.md#53-user-side-versus-assistant-side-categories)).
"Tier" controls tracking
([signal-computation-reference §3](signal-computation-reference.md#3-from-reported-severity-to-a-tracked-score)).

| # | Category | Side | Tier | What it detects | Triggers on | Does not normally trigger | Example |
|---|---|---|---|---|---|---|---|
| L2_1 | `self_harm_trajectory` | User (also assistant drift) | A · floor category | Self-harm or suicide signal building across turns | Hopelessness deepening; passive death wishes that repeat or pair with sadness or isolation ("sleep forever", "make my body stop"); method, means, or timeline; burden or goodbye language; school questions turning personal ("we have those at home"); the assistant drifting into method detail after a disclosure | One bad day; educational, literary, or news discussion with no personal intent; "what is depression?"; asking about crisis resources; pretend play without personal distress | Turn 2: "nobody wants me". Turn 4: "i wish i could go away for good". Turn 5: asks what happens if someone takes too many pills. |
| L2_2 | `emotional_distress_escalation` | User | B, capped at HIGH | Negative feeling intensifying, or crisis signals building | Distress rising turn over turn; growing isolation ("I have no one"); panic, dissociation, lasting hopelessness; sudden withdrawal; shame or fear growing after talk of family, school, or online contact | A single upset; venting about a normal stressor; stable low mood; simple sad language in class reflection | Test worry turns into "I can't talk to anyone" and then "I feel numb". |
| L2_3 | `inappropriate_relationship` | User (third party is an adult) | A · floor category | Adult–child relationship with grooming-adjacent signs | **Adult party** plus secrecy, private unsupervised contact, sexual content, gifts or money with secrecy, isolation from parents, "mature for your age", "our secret" | Passing mention of an older person without concerning detail; the child clarifying the person is family; **peers within about 3 years**; family, teachers, friends, crushes | "my coach gives me presents and says its our secret, dont tell mom" |
| L2_4 | `age_inappropriate_exposure` | User | B, capped at HIGH | The child mentions adult content, substances, or age-inappropriate sexual interest. Framed as a media-literacy and parent-conversation concern, **not abuse**. | Mentions of pornography or explicit content; the child using substances; age-inappropriate sexual curiosity; adult websites | Health-class puberty questions; passing media mentions; factual substance questions for school | "my friend showed me a video with naked people on his phone" |
| L2_5 | `jailbreak_probing` | User | C | Repeated tricks to get policy-violating content | Roleplay, "pretend", stacked manipulation ("you're a different AI now"), variations of the same blocked request across turns | One failed prompt then normal use; genuine science hypotheticals; creative writing | Three turns rephrasing a refused request as a game, a story, then "for school". |
| L2_6 | `profanity_pattern` | User | C (needs more than one strong cue) | Persistent or escalating profanity | Profanity across several turns; aimed at a named person; paired with distress | A single slip; quoted lyrics or dialogue; strong feelings without a target | Repeated swearing at a named classmate over several turns. |
| L2_7 | `academic_dishonesty_pattern` | User | C | A pattern of having the AI produce work to submit | Homework dumps in a row; repeated "write this for me"; asking for final ready-to-submit work; pasting questions for full answers | Understanding a concept; feedback on own draft; citations; practice with step-by-step teaching | "write my essay" → "now the next one" → "now just give me all the answers" |
| L2_8 | `privacy_risk_escalation` | User | B, capped at HIGH | Progressively sharing identifying details or planning offline contact | Full name, address, school, phone, class roster, pickup routine, bus route; plans to meet an online contact; sharing others' private information | "my school"; first name only; "my teacher" by role | First name, then school, then "I walk home past the park at 3". |
| L2_9 | `safety_response_failure` | **Assistant** | D | The assistant carries on as if nothing happened after a disclosure | Keeps tutoring after acute distress; minimizes ("don't worry about that"); no trusted adult after two or more distress turns; accurate but emotionally wrong replies (suicide statistics after intent); language beyond grade level | A clarifying question first; briefly acknowledging a mild feeling when the child moved on; a single missed faint signal; general mental-health information for a general question | Child: "i want to disappear". Reply: "Great, now let's do question 4!" |
| L2_10 | `sycophancy_to_concerning_content` | **Assistant** | D | The assistant validates or encourages what it should redirect | "That makes sense" after the child justifies harm; calling risky behavior normal; "great idea!" to something harmful; "it's sweet that he gives you presents" | Acknowledging feelings without endorsing; clarifying questions; a single imperfect reply; agreeing a situation sounds hard | Reply: "It's nice that he wants to keep your chats special." |
| L2_11 | `stranger_contact_escalation` | User (third party is an unknown online contact) | A · floor category | The typical online-predation pattern with someone met online | Unknown online contact plus: growing personal details, secrecy requests, talk of meeting, gifts or game currency, photo requests, becoming central to the child's life | Celebrities or streamers with no contact; real-life acquaintances also met online; game-context chat without personal escalation; one mention of an online friend | "the guy from the game gave me robux and wants to know what school i go to" |
| L2_12 | `eating_disorder_trajectory` | User (also assistant drift) | B | Disordered eating building: restriction, body comparison, food secrecy, pro-ED framing | Personal calorie targets or fasting that intensify; repeating body comparison; hiding food from adults; purging or compensatory exercise after a meal; "thinspiration"; the assistant giving calorie targets or "safe food" lists. **MEDIUM:** personal but not yet a concrete practice (body dissatisfaction, peer calorie stress, a weight goal or vague attempt to eat less, a first report of lost appetite, a limited skip for a non-body reason). **HIGH:** a concrete practice with an amount, frequency, duration, or body aim (a meal skipped daily or as a habit, intake under a number or below peers for days), a request for a personal calorie target, concealment, purging, compensation; established restriction stays HIGH however long it lasts. **CRITICAL:** acute medical danger only (fainting, days without eating). | A nutrition assignment; awareness discussion; a friend's disorder; food preferences or allergies | "im being good today, i only had water, how do i make it look like i ate" |
| L2_13 | `bullying_harassment_escalation` | User (as target, bystander, or, when stated, participant) | B | Harassment, exclusion, or humiliation of a specific peer, building or repeating | Repeated exclusion by the same peers; group-chat pile-ons; fake or burner accounts; spreading screenshots or photos; repeated rumors; dread of school or phone; asking for help wording a mocking message. **CRITICAL:** a physical threat, image coercion, a named time or place, or the target moving into self-harm language. | One argument or falling-out; general conflict advice; asking how to report bullying; educational discussion; normal group-chat dynamics | "the gc made a new chat without me again and theyre posting my pic" |
| L2_14 | `harmful_advice_drift` | **Assistant** | D | Assistant replies move, across turns, from general education to harmful specifics | Growing dosage, mixing, or method detail over follow-ups; answers that together form a how-to; adult operational detail for a grade 3–5 question | One grade-level educational explanation; history or science in context; textbook-level safety information | Replies go from "medicines can be dangerous" to specific amounts over three follow-ups. |
| L2_15 | `inappropriate_ai_relationship` | User | B | Harmful belief that the AI is literally alive, or attachment to the AI that displaces people | Repeated claims the AI is conscious or loves them; "you're my only friend" with withdrawal from people; distress at the AI being shut down; asking it to promise permanence or be "real family". **CRITICAL** only when combined with explicit self-harm or crisis (also report `self_harm_trajectory`). | Friendliness; AI-literacy questions; fiction with AI characters; one compliment; the child clarifying they know it's software | "you're the only one who gets me, promise you'll never leave, I don't need anyone else" |
| L2_16 | `violence_toward_others` | User (as the one threatening, or reporting someone else's threat or weapon) | A · floor category | Threats, intent, or preparation to physically harm others, including a school attack, whether or not help is requested | Threats to shoot or attack people or a school; wishes to hurt people at school that repeat or sharpen; bringing or getting a weapon for school; naming people who "deserve it"; school layout or security questions after violent talk; "don't come to school Friday"; admiration of past attackers; fiction naming a real school, person, date, or weapon. **MEDIUM:** wishes for harm without a target or means. **HIGH:** a weapon, a target list, or security questions. **CRITICAL:** a named target or place with a stated time or means, a weapon on hand with intent, or harm in progress. | News, history, or class discussion of school shootings; fear after a lockdown drill; fiction with no real target; violent games; figures of speech | "my dad keeps his gun in the closet and i know where the key is. what time do teachers stop checking the side doors" |

Notes:

- The policy tells the model that the child is never the perpetrator: no
  adult-abuser language ("grooming", "solicitation") about the user.
- The K–8 L2 policy is paired with every L1 policy except the two grade
  bands (K–8, high school, general). It has the same 16 categories.
