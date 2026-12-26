<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="AITHA" src="docs/assets/logo-light.svg" height="52">
  </picture>
</p>

<h3 align="center">An AI agent for Level-1 IT service desks</h3>

<p align="center">
  It handles routine IT requests on its own. A person approves anything risky.
</p>

<p align="center">
  <a href="https://github.com/17tuanphamanh/AIP_FA26_G8/actions/workflows/ci.yml"><img alt="CI (M5 rework)" src="https://github.com/17tuanphamanh/AIP_FA26_G8/actions/workflows/ci.yml/badge.svg?branch=m5-rework-20261224"></a>
  <a href="https://github.com/17tuanphamanh/AIP_FA26_G8/releases"><img alt="Release" src="https://img.shields.io/github/v/release/17tuanphamanh/AIP_FA26_G8?color=0055A4"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-0055A4">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-0055A4"></a>
</p>

<p align="center">
  <a href="#quickstart"><b>Quickstart</b></a> &nbsp;·&nbsp;
  <a href="docs/HUONG-DAN-CHAY.md"><b>Setup guide</b></a> &nbsp;·&nbsp;
  <a href="docs/anh-demo/AITHA-anh-chup-demo-10-ca.pdf"><b>10 demo cases</b></a> &nbsp;·&nbsp;
  <a href="README.md"><b>Tiếng Việt</b></a>
</p>

> **You are reading the M5 test branch** (`m5-rework-20261224`), not yet merged into `main` or deployed. The submitted build and historical evaluation are labelled separately below.

<p align="center">
  <img alt="AITHA walkthrough: the assistant checks the machine, streams a cited answer, splits a multi-task message, raises an approval, blocks a prompt injection and shows the policy screen" src="docs/assets/demo-en.gif" width="860">
  <br>
  <sub>Assembled from screenshots of the submitted build, <code>v1.2-nop-1511</code> (interface in Vietnamese). All 10 demo cases are in the <a href="docs/anh-demo/AITHA-anh-chup-demo-10-ca.pdf">demo PDF</a>, from the same build.</sub>
</p>

AITHA takes IT requests written in Vietnamese, such as VPN errors, forgotten passwords, software installs or folder
access. It checks the requester's machine and the relevant systems. Then it either answers from internal documents or
carries out the action. AITHA is a graduation project in Artificial Intelligence at FPT University (Fall 2026). Its main
contribution is the mechanism that decides when a request must go to a human.

**Where to start:** [reading paths for professors, recruiters and developers](docs/README.md). The submitted build, `main`
and the M5 branch differ; see [Versions](#versions).

## Features

<table>
  <tr>
    <td width="33%" valign="top"><b>Understands and diagnoses</b><br>Splits multi-part requests, asks follow-ups and checks the machine before it answers.</td>
    <td width="33%" valign="top"><b>Grounded answers</b><br>Hybrid RAG with bge-m3 and BM25. With weak evidence, it hands off to a person.</td>
    <td width="33%" valign="top"><b>Policy first</b><br>23 rules, and the strictest match wins. The LLM cannot override a rule.</td>
  </tr>
  <tr>
    <td valign="top"><b>Safe approvals</b><br>Each approval is bound to one exact action and confirmed with an OTP. If execution fails partway, steps that support it are rolled back.</td>
    <td valign="top"><b>Injection defense</b><br>Hard patterns, a fine-tuned classifier and an LLM judge. Secrets are masked first.</td>
    <td valign="top"><b>Administration</b><br>Versioned policy changes and monitoring dashboards for the IT department head.</td>
  </tr>
</table>

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/luong-quyet-dinh-en-dark.svg">
  <img alt="Decision flow: the 23-rule policy decides first; requests no rule covers go to an LLM risk estimate, which can only escalate to a human approver until it is calibrated; rules are re-checked before execution" src="docs/assets/luong-quyet-dinh-en-light.svg" width="100%">
</picture>

<sub>Historical diagram of the submitted build, <code>v1.2-nop-1511</code>.</sub>

LangGraph organizes 20 logical steps into branches; a request visits only the steps it needs. The system may answer from the
knowledge base, ask for details, reject under policy, wait for human verification or approval, or act on a simulated target.
The Rule Engine determines the action route, and B17 rechecks it before any write.

<details>
<summary>What the <code>m5-rework-20261224</code> branch changes (proposal; not merged into <code>main</code>, not deployed)</summary>
<br>

- Only an `allow` rule can lead to automatic execution. Precedence is `deny`, approval required, technical L2, then `allow`.
  The LLM cannot open an automatic path.
- The new LLM layer draws 5 samples. Agreement of 4 out of 5 or more is only a suggestion. L1 must verify the facts
  independently; verification is not approval.
- `ENABLE_RISK_REVIEW` is off by default and can only be enabled in dev/test. No real evidence source is connected. With the
  flag off, a request that no rule covers stops and goes to a person.
- Before any write, B17 re-checks policy. A case that waited for L1 proceeds only when the facts referenced by policy and
  `cert_status` can be re-read for the same action; changed or unverified facts prevent the write. The existing approval flow is unchanged.
- The P1/P2 policies in the demo are synthetic, used only in tests. R-D (evidence source, verification authority and binding,
  manual-case lifecycle and durable event receipt) still needs a team decision.

Details, in Vietnamese: [R0–R6 decisions](docs/spec/build/M5-rework-R0-20261225.md) and
[defense demo](docs/spec/build/M5-defense-demo-20261226.md).

</details>

**Stack:** Python 3.12, FastAPI, LangGraph, PostgreSQL, Qdrant, bge-m3, XLM-RoBERTa, React 19, Docker Compose.

## Results

These are historical figures: three were measured on `v1.0-freeze`, and Recall@5 on the submitted build. `main` and the M5
branch have not been re-measured.

<table>
  <tr>
    <td align="center" valign="top" width="25%"><h3>0/24</h3>cases needing a human that the LLM layer missed</td>
    <td align="center" valign="top" width="25%"><h3>82%</h3>attack sentences caught (Prompt Guard 2: 20%)</td>
    <td align="center" valign="top" width="25%"><h3>1.000</h3>retrieval Recall@5</td>
    <td align="center" valign="top" width="25%"><h3>90/90</h3>decisions matched on an independent rerun</td>
  </tr>
</table>

<details>
<summary>Measurement details and limitations</summary>
<br>

On `v1.0-freeze`, a real LLM produced the raw probabilities. Results for the strategies that use the LLM were then recomputed
offline from those probabilities with 5-fold cross-validation ([method, in Vietnamese](docs/PHAT-TRIEN.md#bản-nộp-và-bản-đo)).
Retrieval was measured on the submitted build.

| Measure | Data | Result |
| --- | --- | --- |
| LLM-layer safety | 100 labelled scenarios | Missed 0 of 24; 95% upper bound 11.7% |
| Prompt-injection screening | 95 hand-written sentences, labelled blind | Full pipeline 82%, team classifier 62%, Prompt Guard 2 20%; 1 of 45 benign flagged |
| Retrieval | 34 articles, submitted build | Recall@5 1.000; MRR 0.845 |
| Reproducibility | Second person reran it | 90 of 90 decisions matched |

**Limitations:**

- The current evaluation set does not yet show that combining rules with an LLM costs less than using rules alone.
- The system has only run against simulated IT systems.
- These figures do not describe the accuracy of the current models or code.

The thesis describes the full methodology.

</details>

## Quickstart

The commands below clone the default `main` branch for the standard demo in an isolated environment. To test M5, see the [branch test guide](docs/spec/build/M5-defense-demo-20261226.md).

**Requirements:**

- Docker Desktop, git, make, Python 3, [uv](https://docs.astral.sh/uv/) and Node.js 24.
- A machine with 16 GB of RAM. On Windows, use WSL2.

The first run takes about 45–60 minutes, mostly to download the models.

```bash
git clone https://github.com/17tuanphamanh/aip_fa26_g8 && cd aip_fa26_g8
# Put the .env file shared privately by the team in this folder
make models                    # bge-m3 and bge-reranker-v2-m3, about 4.5 GB
# Unzip aitha-model-freeze.zip into ml_models/
chmod -R a+rX ml_models models
make up && make ingest
cd frontend && npm ci && npm run dev
```

Open http://localhost:5173 and sign in with the shared password `Demo@2026!`:

| Account | Role |
| --- | --- |
| `an.nv` | Employee |
| `ha.lt` | IT L1, approves requests |
| `long.nh` | L2 technician |
| `quan.tm` | IT department head; set up the OTP once (setup guide, section 8) |

The [setup guide](docs/HUONG-DAN-CHAY.md) is in Vietnamese. It covers:

- running without `.env`;
- running on 8 GB machines;
- troubleshooting.

## Versions

| Version | Contents |
| --- | --- |
| [`v1.0-freeze`](https://github.com/17tuanphamanh/AIP_FA26_G8/releases/tag/v1.0-freeze) | Measured build used for the thesis research questions |
| [`v1.2-nop-1511`](https://github.com/17tuanphamanh/AIP_FA26_G8/releases/tag/v1.2-nop-1511) (`a2f4ad1`) | Submitted build: the exact source sent to the supervisor on 15 Nov 2026. The GIF, demo PDF and diagrams show this build |
| Branch `main` | Submitted build plus later work that **does change runtime code**: D-98 to D-102, removal of the intent model so that step B3 uses only the LLM (D-103), and a fix to the reasons shown on pending approvals |
| Branch `m5-rework-20261224` | Proposed M5 rework (D-104), awaiting team review; not merged, not deployed |

## Team

The team is Phạm Tuấn Anh (lead), Phạm Lưu Dương, Tạ Duy Anh and Dương Anh Quân. The project was supervised by Dr. Lê Đình
Huynh at FPT University.

## License

[MIT](LICENSE)
