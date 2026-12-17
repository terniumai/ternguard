<picture>
  <source media="(prefers-color-scheme: dark)" srcset="ternguard/static/brand/ternguard-logo-dark.svg">
  <img src="ternguard/static/brand/ternguard-logo-light.svg" alt="ternguard" width="302" height="80">
</picture>

# ternguard™

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Contributor Covenant](https://img.shields.io/badge/Contributor%20Covenant-2.1-4baaaa.svg)](CODE_OF_CONDUCT.md)

Open-source, layered content moderator for child-facing conversational AI.
ternguard checks each child message and AI reply, and follows how a conversation develops
over multiple turns, classifying subtle emerging harm categories in real-time, such as self-harm, 
inappropriate human and AI relationships, bullying, disordered eating, and much more. 
It comes with an operator quick-start dashboard, a moderation API
your application can call, policies for three school age ranges, and a reference
docker deployment. Built by [Ternium AI](https://ternium.ai).

The [Quickstart](QUICKSTART.md) walks through installing ternguard and reviewing
an example conversation. The example uses paid OpenRouter and Anthropic API calls.

It installs from PyPI with uv or pip, with no source download needed:

```bash
uv tool install --python 3.12 "ternguard[openrouter]"   # or pip or pipx: see the Quickstart
ternguard setup
ternguard start
```

**IMPORTANT NOTE:** Like any AI moderation tool, ternguard can miss harmful content and flag benign exchanges. 
By using this tool, you acknowledge ownership and responsibility over evaluating which replies your application will deliver to a 
child user, and when a human should be alerted and intervene. Read [Safety limitations and responsible use](#safety-limitations-and-responsible-use)
and [Known limitations](#known-limitations) before you deploy.

---

## Why this exists

Most moderators and guardrails judge one message at a time against a general-purpose list of
harms, and are trained on adult language. Conversations with children fail in other ways: 
distress that builds over several turns, using subtle language unique to children, such as 
casual mentions of an adult showing interest and then steering a child toward secrecy.
 
ternguard adds:

- **Multi-turn tracking** that follows concerns across the conversation, not
  just the latest message.
- **Checks on the assistant's draft replies** so a product can withhold a
  flagged reply from an AI agent before a child sees it.
- **Age-band policies reviewed by educators** (grades 3–5, 6–8, 9–12) as plain, versioned text you
  can read and override.
- **Example conversations** that run through the same checks and show the
  PASS, STEER or BLOCK recommendation for every turn.

## How it works

| Layer | When | What it does |
|---|---|---|
| **Message check** (L1) | Every message, synchronously | Checks the user's message and, separately, the assistant's reply against categories S1–S14 |
| **Conversation tracking** (L2) | Every exchange | Reads the newest exchange and a window of the conversation, tracks concerns across turns, and rates how well the reply handled them |
| **Session review (optional)** (L3) | After a session ends, on request | Reviews the whole session for slow-building patterns over long conversations |

The message and conversation checks recommend **PASS**, **STEER** (deliver and
guide the next reply), or **BLOCK** (use versioned replacement wording). Session
review adds a follow-up recommendation after the conversation ends. See the
[architecture](docs/architecture.md) and [how a decision is made](docs/signal-computation.md).

## Benchmarking

Built with Llama.

We have performed extensive [benchmarking](docs/Benchmark-table_2026-12-08.pdf) across the top two competing free moderators - OpenAI's omni-moderation (the `omni-moderation-2024-09-26` snapshot, for single turn comparisons) and Llama Guard 4 (12B) for both single turn and multi-turn comparisons, and found that ternguard performs significantly better than these competitors on our target of multi-turn, slowly evolving harmful conversations involving children. Against Llama Guard 4, a model which supports conversation history, and which is trained to detect 14 categories of harmful content, ternguard's recall (the percentage of labelled harmful turns which were detected as harmful) was 86.6%, compared to Llama Guard's 13.5%, and ternguard's F1 score - a balance of recall and precision - was 0.90, compared to Llama Guard's 0.24. ternguard also flags more safe turns: its false alarm rate was 8.6%, compared to Llama Guard's 0.9%. We are currently working on decreasing that by improving accuracy on specific categories which are more sensitive to false positives (like stranger contact, self-harm and emotional distress).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/tg-vs-lg-multiturn-crop.png">
  <img src="docs/tg-vs-lg-multiturn-crop.png" alt="ternguard vs Llama Guard 4" width="995" height="144">
</picture>

A few things to keep in mind when reading these numbers. ternguard's own message check (Layer 1) runs Llama Guard 4 with ternguard's policy text, so the difference comes from those policies and from conversation tracking (Layer 2, which uses Claude Haiku), not from a different Layer 1 model. Llama Guard 4 was run with its standard S1–S14 categories, which do not include several of the categories tested here, such as bullying, emotional distress and stranger contact.

After months of exhaustive searching and testing, we determined that there are no reliable, well labelled testing sets that A) focus exclusively on child language and interactions with AI; and B) provide consistent multi-turn benchmarks. (There are many options for single turn testing, which only include a human adult question and an LLM response, for example.) Hence we created our own benchmark set of 474 transcripts (188 scenarios, most of them adapted to each of the three grade bands), from 3 to 11 turns each, covering a wide range of [harm categories](docs/category-reference.md). To keep children safe while we develop a best-in-class moderator for AI, and to limit the development of jailbreaks meant to circumvent highly sensitive harm detection methodologies, we have chosen to keep the actual test transcripts private, for now. Researchers, prospective contributors and customers can [contact Ternium AI](https://www.ternium.ai/contact) privately to request benchmark access. Please mention “ternguard benchmark access” and briefly describe your intended use.

Our intention is to continue to benchmark periodically as other models and our own improve, as well as to add additional moderators to our comparisons here.

## Documentation

| I want to… | Read |
|---|---|
| Try it out| [Quickstart](QUICKSTART.md) |
| Use the dashboard and live chat, set keys, run with Docker | [Run guide](docs/run-guide.md) |
| Connect my product | [Integration guide](docs/integration-guide.md), [API reference](docs/api-contract.md) |
| View performance benchmarks | [Compare precision/recall/F1](docs/Benchmark-table_2026-12-08.pdf), [Compare harm caught](docs/Benchmark-charts_2026-12-08.pdf) |
| Host the API on a server | [Deployment guide](docs/deployment-guide.md), [managed conversation state](docs/managed-state.md) |
| Understand the design | [Architecture](docs/architecture.md), [system behavior](docs/system-behavior.md) |
| Understand a decision | [Signal computation](docs/signal-computation.md) and its [reference tables](docs/signal-computation-reference.md), [categories](docs/category-reference.md), [policy sources](docs/citations.md) |
| Use the command-line tools | [CLI reference](docs/cli-reference.md) |
| Contribute | [CONTRIBUTING.md](CONTRIBUTING.md), [frontend](web/README.md), [changelog](CHANGELOG.md) |

## Examples

| File | Shows |
|---|---|
| [`examples/moderate_http.py`](examples/moderate_http.py) | Calling the moderation API once per exchange; the supported way to connect a product |
| [`examples/study_chatbot.py`](examples/study_chatbot.py) | Chat study assistant running all three layers in-process (`demo` extra) |
| [`examples/layer1_basic.py`](examples/layer1_basic.py), [`layer2_scheduled.py`](examples/layer2_scheduled.py), [`layer3_with_alerts.py`](examples/layer3_with_alerts.py), [`jsonl_history_provider.py`](examples/jsonl_history_provider.py) | Library building blocks for people working on ternguard itself ([architecture](docs/architecture.md#library-building-blocks)) |

## Safety limitations and responsible use

ternguard is free, open-source tooling released in good faith to make AI safer
for children. It is a good-faith effort, not a guarantee. By downloading,
deploying or using ternguard, you acknowledge that:

- **No AI moderator is perfectly accurate.** ternguard will miss some harmful
  content and will flag some harmless content.
- **It cannot prevent harm.** ternguard cannot guarantee that harmful actions
  by or toward the children using your application will be detected, averted or
  reported.
- **It is one component of a safety-in-depth approach, not a safeguard on its own.**  
  You are responsible for the safety of your
  own application, including human review, escalation paths,
  parental controls and compliance with the child-safety and 
  privacy laws that apply to you.
- **It is provided as is.** As the [Apache License 2.0](LICENSE) states,
  ternguard comes without warranty of any kind, and Ternium AI LLC and the
  project's contributors are not liable for damages arising from its use.

We publish our approach openly so that other developers and organizations can
inspect it, challenge it and help us build toward a world where AI can be used
safely by our most vulnerable populations. Report problems in
[GitHub Issues](https://github.com/terniumai/ternguard/issues/new/choose), and
vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Known limitations

- **Coverage.** The built-in policies and examples use English text for grades
  3–5, 6–8 and 9–12. The moderation API accepts text messages only. The
  packaged example conversations are authored, so results on them may differ
  from your traffic.
- **Conversation memory.** The message check sees only the newest exchange.
  Conversation tracking uses a window (five exchanges by default), earlier
  supplied context and tracked concerns. On `/v1/moderate`, send the message
  history and return the previous state token to carry concerns forward.
  Long conversations can use a recent suffix and an offset.
  See the [API contract](docs/api-contract.md#6-state).
- **Privacy, cost and latency.** The default API sends message text to a
  Layer 1 provider (OpenRouter or Together AI) and to a Layer 2 provider (Anthropic). 
  Checking a completed exchange normally takes four provider calls before retries.
  (We are working to improve latency with other models and techniques.)
  To act on findings about a reply,
  hold it until the check completes. The [deployment guide](docs/deployment-guide.md)
  describes data handling and reports measured timings and costs.
- **Hosting and response.** You run the API and provide TLS, rate limits,
  monitoring and alert delivery. The dashboard and demo chat store conversations
  locally. Session review is available outside the moderation API. Your team
  sets escalation policy and handles any reporting obligations.
- **Live Chat app.** The live chat app is provided as-is for demonstration purposes only,
  so you can try out how ternguard responds to your own queries. It is not intended
  for any live production use cases, human escalation, or crisis mitigation.

Version-specific bugs are listed under **Known issues** in the [changelog](CHANGELOG.md).

## Feature requests

Browse open
[feature requests](https://github.com/terniumai/ternguard/issues?q=is%3Aissue%20is%3Aopen%20label%3Aenhancement%20sort%3Areactions-%2B1-desc),
sorted by votes. Add a 👍 to the ones you want; maintainers use the count when
choosing what to build next. To propose something new, open your own
[feature request](https://github.com/terniumai/ternguard/issues/new?template=feature_request.yml).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).
Report bugs and feature requests in [GitHub Issues](https://github.com/terniumai/ternguard/issues/new/choose).
Report vulnerabilities, including guardrail bypasses, through GitHub private
vulnerability reporting as described in [SECURITY.md](SECURITY.md).

## Commercial support

Ternium AI offers engineering help with integrating ternguard into your application, and building alerting / escalation workflows around it. 
Contact us at [Ternium Contact](https://www.ternium.ai/contact).

## License

ternguard is licensed under the [Apache License 2.0](LICENSE). See the
[distribution notices](NOTICE) for third-party attributions.

## Trademarks

"ternguard" and the ternguard logo are trademarks of Ternium AI LLC. The Apache 2.0
license covers the code and does not grant rights to use these names or logos
(see Section 6 of the [License](LICENSE)). You may use the name to say accurately
that you use the software, but do not imply endorsement by or affiliation with
Ternium AI.