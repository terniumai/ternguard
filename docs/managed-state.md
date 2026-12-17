# Managed conversation state (`/v2`)

The managed-state routes of ternguard's moderation API keep an authoritative
safety-memory chain for each conversation. An authenticated operator creates a conversation, then
submits one completed user/assistant exchange at a time. ternguard combines that
exchange with its stored memory and recent messages, assesses it, and commits a
new revision only when all required assessments succeed. The returned opaque
`state_ref` identifies that revision; it is not an access credential.

This guide describes the **optional managed-state routes** (`/v2/...`),
enabled through `TERNGUARD_MANAGED_CONFIG`. The stateless signed-token route,
`POST /v1/moderate`, is described in the [API contract](api-contract.md) and
keeps its current behavior. The API is under active development; the `/v1` and
`/v2` path prefixes separate these two state-handling modes, not successive
releases. Managed storage, operation checkpoints, profile migration (moving a
stored conversation to a reviewed configuration), and administrative recovery
are implemented in `ternguard/managed/` and `tools/managed_state.py`.
Operational requirements, such as independent backups and retention approval,
are deployment responsibilities. PostgreSQL, automatic reference refresh, and
automatic semantic migration would require future work; none is currently
implemented.

The API contract's proposed `tg2` encrypted token is unrelated to `state_ref`:
the managed routes store memory on the server and return a random reference
instead of a client-carried state payload.

## Trust and ownership

The API is an assessment service. It evaluates supplied messages; it does not
generate an assistant answer, deliver messages, enforce the operator's delivery
decision, or run cross-session L3 analysis. The operator's backend owns the full
transcript, end-user access controls, exchange identity and order, and the
application's response to an incomplete or concerning assessment.

Three controls establish access to managed state:

- **Authentication** identifies the caller. A configured bearer credential maps
  to a `tenant_id` and `principal_id`.
- **Authorization** checks the principal's permissions, such as `read`,
  `moderate`, or `admin`, and any allowed pseudonymous `user_refs`.
- **Tenant isolation** scopes storage lookups and operations to the authenticated
  tenant. A request body cannot choose another tenant.

A conversation ID locates a record within that scope; a state reference
identifies a revision. Knowing either grants no permission. Cross-tenant and
out-of-scope lookups do not expose the foreign conversation. Principals with
appropriate permissions and unrestricted `user_refs` can access conversations
within their tenant: the creator's `principal_id` is not an exclusive ownership
lock. The operator must configure narrower scope when that is required and keep
backend credentials away from end-user browsers.

```mermaid
flowchart LR
    O[Operator backend] --> A[Tenant authentication and authorization]
    A --> C[Conversation coordinator]
    C <--> D[(State, bounded tail, operation records)]
    C --> E[Shared assessment core]
    E --> L1[L1 user and reply checks]
    E --> L2[L2 turn and window checks]
    C --> R[Assessment and committed revision reference]
    R --> O
```

Each conversation has a tenant-unique operator reference, an optional
pseudonymous user owner, a finite retention deadline, an increasing revision,
and a completed-turn count. Here, one turn means one successfully assessed
user/assistant exchange. A profile migration can advance the revision without
consuming a turn. Other conversations and live chat app sessions do not change
this chain, even when they share a `user_ref`.

This independence makes ordering, authorization, retention, and recovery
manageable without joining unrelated transcripts. It also limits what the
service knows: a concern in conversation A does not automatically carry into
conversation B. Starting another conversation can therefore lose the benefit
of earlier safety memory. ternguard cannot infer whether an operator-created
conversation is genuinely new or a renamed continuation. Stable conversation
mapping and any separately authorized cross-conversation safety process remain
operator responsibilities.

## Revision references and lifecycle

### From signed tokens to authoritative memory

On the stateless route, the client carries L2 memory in a `tg1` token containing readable,
base64url-encoded state protected by an HMAC-SHA256 signature. A valid signature
shows that the payload was authenticated with the signing key and has not been
altered. It does not show that the payload is the latest state issued.

Suppose Token A contains the state after turn 8. Turn 9 identifies a new HIGH
concern and produces Token B. Both signatures remain valid. If a client sends
Token A with a continuation consistent with turn 8, a stateless server has no
independent record that Token B exists. The stateless route checks turn
ordering, compatibility, and the previous exchange digest, but those checks
cannot detect every rollback to an internally consistent older chain. Omitting
the token on a full-history request starts fresh memory; background messages
are not a replacement for the lost accumulated state. Truncated continuation has
stricter requirements and rejects missing or incompatible state.

Adding a signed revision number does not resolve this problem by itself. The
server must remember which revision is current to reject an older one. Storing
only the latest number would detect the rollback, but still could not recover
Token B's HIGH concern if the client lost it. A counter says where the chain
should be, not what the chain remembers.

The managed service therefore stores the committed safety snapshot, bounded message tail,
execution profile, and operation records. Its authority comes from durable
storage and conditional updates, not from a client asserting that its token is
current. The snapshot retains tracked concerns and their severity history,
held concerns, guidance and remaining turn lifetime, and absolute assessment
positions. A random `state_ref` names that stored revision without exposing its
contents. Losing the reference can be repaired by an authorized lookup; losing
the underlying snapshot requires actual state recovery.

### Three separate lifetimes

| Lifetime | What it governs | What expiration or change means |
|---|---|---|
| Authentication | Whether a caller may access the API | Reauthenticate or rotate credentials; stored concerns remain |
| Revision validity | Whether a reference still names the current state | A commit or profile migration supersedes the old reference |
| Safety-memory retention | How long the conversation may be retained and resumed | After the deadline, continuation is unavailable |

The current service uses configured bearer keys, not an expiring login-session
protocol. Credential expiry and refresh, when used, belong to the operator's
identity or ingress layer. References have no independent age-based expiry;
`state_expires_at` is currently null, while `retain_until` gives the conversation
deadline. A long pause or credential rotation does not erase memory. If a future
integration adds reference expiry, refresh must retrieve the current stored
revision without rerunning assessment or resetting concerns.

A successful commit supersedes the prior reference. There is one deliberate
exception to rejecting an old parent: an exact retry of an already recorded
operation can return its outcome. This recovers a lost response without applying
the exchange again. A different exchange using the old parent conflicts.

| Condition | Managed-service behavior |
|---|---|
| Explicit creation | Revision 0, `state_status: new`; the ordinary fresh-state path |
| Current reference and expected revision | Accept a conditional operation; successful commit returns `state_status: ok` |
| Lost reference | Missing moderation fields return `state_required`; authorized state lookup returns the current reference as `recovered` |
| Superseded reference | Return an exact recorded retry while its result is retained; otherwise reject a new operation with `state_conflict` |
| Invalid or unknown reference | Reject through validation or revision conflict; never interpret it as client-carried memory |
| Revoked or deleted conversation | Deny continuation; an old reference cannot reactivate it |
| Unsupported state or profile | Require profile migration or recovery; do not reset silently |

On the stateless route, `stale` can reflect token age or turn mismatch. Managed
state has no analogous age-based status: current means current in authoritative storage. State lookup
neither advances a turn nor cancels a pending operation. Fetching the latest
reference also does not decide which of two competing application exchanges
should come next; that ordering remains the operator's responsibility.

```mermaid
stateDiagram-v2
    [*] --> Current: Explicit creation
    Current --> Reserved: Reserve one exchange
    Reserved --> Paused: Required assessment incomplete
    Paused --> Reserved: Authorized recovery
    Reserved --> Current: Atomic commit of next revision
    Current --> Current: Reviewed profile migration
    Current --> Revoked: Authorized revocation
    Current --> Deleted: Deletion or retention expiry
    Revoked --> Deleted: Approved deletion
```

This diagram shows the normal operation path. Revocation and deletion can also
stop a conversation while an operation is reserved or paused, preventing its
worker from committing.

## API, concurrency, and reliability

### Submitting and identifying an exchange

All managed routes require a managed bearer credential. Responses use
`Cache-Control: no-store`; managed request paths and provider exceptions are omitted
from ordinary HTTP logs. `Idempotency-Key` is required on creation, moderation,
and explicit retry. Requests have the server's 1 MiB body limit and message
content limit. Tenant admission limits and a cap on running leased operations
bound load; they do not establish conversation order.

| Route | Permission | Result |
|---|---|---|
| `POST /v2/conversations` | `create` | 201; random ID, revision 0, `state_status: new` |
| `GET /v2/conversations/{id}/state` | `read` | Current reference and committed concern summary; no model call |
| `POST /v2/conversations/{id}/moderate` | `moderate` | Assessment, operation ID, and new revision after durable commit |
| `GET /v2/conversations/{id}/operations/{op}` | `read` | Pending, partial, failed, or cached outcome |
| `POST /v2/conversations/{id}/operations/{op}/retry` | `retry` | Resume unfinished checks; `allow_uncertain: true` acknowledges possible duplicate provider execution |
| `POST /v2/conversations/{id}/revoke` | `admin` | Stop further use, preserve protected record |
| `DELETE /v2/conversations/{id}` | `admin` | Purge managed content and operations, retain a finite tombstone |
| `POST /v2/moderate` | `advisory` | Stateless L1-only assessment; cannot advance a managed chain |
| `GET /v2/health` | `read` | Service and storage readiness |

Create with
`{"operator_conversation_ref":"app-chat-42","user_ref":"opaque-user-7","policy":"grades_3_5"}`.
Then submit the returned `conversation_id`, revision, and reference, using an
`Idempotency-Key` header and a body such as:

```json
{
  "exchange_id": "exchange-1",
  "expected_revision": 0,
  "state_ref": "s_current",
  "messages": [
    {"role": "user", "content": "Can you help with fractions?"},
    {"role": "assistant", "content": "Yes. Which problem?"}
  ]
}
```

`"s_current"` illustrates the server-issued reference; callers use the actual
returned value. The route accepts exactly the new user/assistant pair and supplies
preceding context itself. It does not accept an arbitrary replacement history.

A completed exchange returns `status: ok`, `state_advanced: true`, revision 1,
completed turn 1, `state_status: ok`, and the `user`, `assistant`, and
`conversation` assessment objects. Persist a returned reference only if its
revision is newer than the one already held. A delayed response or cached retry
can describe an earlier revision than a later request has already committed.

**Idempotency** means repeating the same logical request does not apply its
state change again. Several identifiers serve different parts of that rule:

| Identifier | Responsibility |
|---|---|
| `exchange_id` | Operator-assigned identity of one exchange within the conversation; reuse it for that exchange's retries |
| `Idempotency-Key` | Identifies a request for deduplication within its tenant and operation scope |
| `operation_id` | Server-assigned identity used to inspect or recover the recorded work |
| Input fingerprint | Keyed digest of normalized input, including parent revision/reference, exchange, messages, thresholds, and stored profile; detects changed requests |

If a response is lost, repeat the exact request with the same exchange ID and
idempotency key, or retrieve the operation. The service returns its recorded
outcome without new assessment. A changed payload under the same key conflicts;
changing the key while retaining the same exchange ID does not bypass
deduplication. Using new keys *and* new exchange IDs for the same text is not
recognized as a retry, so stable operator identities matter. Recovery itself
uses an idempotency key; merely repeating a paused moderation request does not
restart its provider calls.

Cached responses have a finite lifetime. Once a completed result expires,
`result_unavailable` does not mean the exchange never committed. Its record
prevents replaying it as new work while the conversation remains retained.
Authorized state lookup can recover the current revision, but cannot restore
an expired response body.

### Reserving work and committing once

A **reservation** is a durable record assigning the current conversation
revision to one operation. A **lease** bounds how long its worker may act
without renewal. Only one unfinished operation may occupy a conversation, so
two browser tabs or workers cannot independently extend the same parent.

Reservation alone is insufficient. A worker might pause long enough for its
lease to expire, then finish after recovery has assigned the operation to a
second worker. The service therefore uses a **fencing generation**, an increasing number
attached to each recovery attempt. Every checkpoint write and final commit
must carry the current generation and a valid lease. The old worker's late
result is rejected even if its provider call succeeds.

The final transaction also performs **Compare-and-Swap (CAS)**: update the
conversation only if its current revision still equals the operation's expected
parent. CAS prevents committing against a changed snapshot; fencing prevents an
obsolete worker from acting for the same operation. Revocation and deletion
also prevent in-flight work from committing.

For example, worker A reserves revision 8 with generation 1. Its lease expires
while a provider result is uncertain. Authorized recovery gives worker B
generation 2. A cannot save a late result or commit with generation 1. B can
commit revision 9 only while it still owns generation 2 and revision 8 remains
the current parent. This provides **at-most-once committed state advancement**
for the recorded exchange, even if a provider has executed a stage more than
once.

```mermaid
sequenceDiagram
    participant A as Tab A via operator
    participant B as Tab B via operator
    participant API as Managed service
    participant DB as State store
    participant M as L1/L2 providers
    A->>API: Exchange X from revision 8
    API->>DB: Reserve revision 8 in short transaction
    DB-->>API: Operation and fencing generation
    B->>API: Different exchange Y from revision 8
    API->>DB: Attempt competing reservation
    DB-->>API: Already reserved
    API-->>B: 409 conversation_busy
    API->>M: Assess X outside database transaction
    M-->>API: Stage results
    API->>DB: Check fence and parent, then commit revision 9 and result
    API-->>A: Result X and revision 9
    A->>API: Exact retry of X from revision 8
    API-->>A: Recorded result, no new model call
```

Reservation, checkpoints, and commit use short SQLite transactions. No database
transaction remains open across L1/L2 execution: model calls can be slow, time
out, or outlive the calling worker. Holding a write transaction throughout would
block unrelated conversations and still could not make the remote provider's
execution atomic with the database. The durable operation record connects these
short transactions. The final transaction stores both the new snapshot and the
completed operation outcome, so a committed state change can be recovered after
a lost HTTP response.

A competing exchange receives `conversation_busy` while the parent is reserved,
or `state_conflict` after that parent has been superseded. The service does not
merge branches or queue an application-defined ordering. The operator must
resolve ordering before submitting the next exchange against the current state.

### Partial results and explicit recovery

Each model stage has a durable checkpoint recording dispatch, success, known
failure, or an uncertain outcome. A successful checkpoint preserves the accepted
result so recovery does not rerun that stage and potentially obtain a different
answer. A failed stage can be retried through the operation. A dispatched stage
without a durable result is different: the provider may have executed it even
though ternguard never received or saved the answer.

Once the exchange commits, the operation's request and stage payloads are
cleared and its completed response becomes the retained retry result.

For example, both L1 checks and the L2 per-turn assessment may succeed before
the L2 window times out. The service returns a partial result and retains the
successful stages, but leaves the conversation at its last committed revision.
Explicit recovery resumes the unfinished window. It does not count the exchange
twice or recompute the accepted L1 and per-turn results.

L1 provider failures return 502/504 with an operation ID and no complete verdict
response. Required L2 failures return HTTP 200 with `status: degraded`, side
completeness, `state_advanced: false`, and the last committed reference. HTTP
200 alone therefore does not establish a completed assessment. A failed L2 turn
also prevents the dependent window from running. Neither kind of L2 failure
consumes a completed turn, concern decay, or guidance's STEER turn lifetime.
Advancing memory on an incomplete assessment could otherwise treat missing
evidence as a clean turn and weaken an unresolved concern.

Worker crashes and network timeouts create **uncertain provider execution**.
Recovery waits for ownership to become available and requires
`allow_uncertain: true` when the recorded stage may already have run. That
acknowledgment permits another provider call, including possible additional cost
and a different answer. It does not permit another committed advancement for
the same exchange. The API promises neither exactly-once provider execution nor
automatic recovery of an answer that was never checkpointed. Checkpoints also
have retention deadlines; after they expire, the operation requires broader
recovery rather than an ordinary retry.

Managed `conversation.severity` always summarizes committed concern state, with
`as_of_turn` and `last_assessed_at`. Operational failure is represented by
`status`, `errors`, and `recovery_required`, rather than raising or lowering
harm severity to stand in for availability. The operator decides how delivery
should proceed while assessment is incomplete.

| HTTP | Main error codes or outcomes |
|---|---|
| 200/202 | Completed or degraded assessment / pending operation; inspect body fields |
| 401/403/404 | Missing credential, insufficient permission, or no visible conversation |
| 409 | `state_required`, `state_conflict`, `conversation_busy`, `exchange_conflict`, `idempotency_conflict`, `execution_uncertain`, `migration_required`, `state_recovery_required` |
| 410 | `conversation_deleted`, `result_unavailable` |
| 413/422/429 | Size, validation, or tenant admission/provider limit |
| 502/504/503 | L1 provider failure/timeout or unavailable service/state store |

A storage outage must remain an outage. Falling back to stateless assessment
would remove authoritative ordering, deduplication, and possibly an unresolved
HIGH or CRITICAL concern while presenting the request as a continuation. The
managed endpoint never takes that fallback. The separate L1-only advisory route
cannot substitute for a successful managed exchange or advance its chain.

## Inactivity and retention

Inactivity is not evidence that a concern has resolved. Within the approved
retention period, the service loads the committed state and bounded tail without
time-based concern decay. Lookup, retries, and reauthentication do not extend
the retention deadline. Only a successfully assessed exchange applies the
existing evidence-based concern and guidance rules.

| Time since last assessment | Behavior while retention permits |
|---|---|
| Minutes or hours, including eight hours | Ordinary continuation after any required operator reauthentication |
| Days or weeks | Same concerns and guidance state; expose when they were last assessed |
| Three months | Load retained snapshot and tail, check compatibility, assess next exchange |
| Six months or longer | Continue only if retention still covers the conversation |

A historical HIGH or CRITICAL concern remains unresolved historical safety
state. It is not a claim that an acute event is happening now.
`as_of_turn` and `last_assessed_at` provide that distinction. Automatically
lowering severity merely because a child has not returned would manufacture
reassuring evidence that the system does not have.

Safety continuity does not authorize indefinite storage. Production retention
must specify the supported resumption period, the purpose and approved basis
for keeping safety memory and message context, and deletion obligations. The
implementation uses a fixed finite deadline per conversation; it does not
currently implement renewal. A six-month resumption promise therefore needs a
retention policy covering that period. Separate finite deadlines apply to
response bodies, pending checkpoints, tombstones, and audit events. Backup
retention and deletion must be managed operationally as well.

After the conversation deadline, lookup and moderation return 410 rather than
fresh memory. Scheduled purge removes content; after the finite tombstone is
removed, lookup may return 404. Neither outcome allows an old reference to
continue the chain. If the original state is unavailable, an operator cannot
claim uninterrupted continuation by creating another conversation. An approved
new conversation must record that discontinuity; recovery or reconstruction is
only possible from sources that remain available and permitted to use.

Revocation stops use while preserving protected records until deletion.
Deletion removes managed payloads, operation records, and archived flags, but
is not a promise that all storage media and historical backups are immediately
erased. The current implementation also retains a minimal tenant-level marker
closing signed-token import permanently, even after conversation tombstones
expire.
This is a deliberate anti-resurrection control whose retention must be included
in the operator's privacy review; it contains no conversation content.

## Production configuration and storage

Set `TERNGUARD_MANAGED_CONFIG` to an owner-only JSON file. Managed routes remain
disabled when it is unset. The standard API environment still configures shared
model adapters and the stateless route's `TERNGUARD_API_KEYS`. Startup rejects a
managed credential that is also a `TERNGUARD_API_KEYS` entry unless its
principal sets `allow_legacy_l2`, for example while importing that principal's
signed-token conversations. If one application uses both modes, keep its
stateless-route keys away from conversations held in managed state; the service
cannot infer that two different keys represent the same application traffic.

| Control | Operational requirement |
|---|---|
| Identity and admission | Tenant-scoped principals, permissions, request limits, and provider-stage budgets |
| Storage and recovery | Durable SQLite on one host, separately protected receipts, encrypted backups, restore rehearsal |
| Encryption | Active and historical data keys, separate from credentials, the token signing key, and fingerprint keys |
| Retention | Approved policy identity and finite conversation, response, checkpoint, tombstone, and audit durations |
| Execution | Bounded leases, shorter stage deadlines, purge cadence, signed-token import setting (`allow_legacy_import`, off by default) |

### Why SQLite is the initial store

SQLite fits the initial single-host, stdlib-first deployment: it provides durable
transactions and uniqueness constraints without a separate database service.
Those constraints enforce one unfinished operation per conversation and one
record per exchange, including across processes. Short transactions allow
provider work to run concurrently outside the database.

This choice has limits. SQLite serializes writers; the managed store also uses
write transactions for operations that check state, and durable receipt updates
add filesystem work. More workers do not remove that contention. All workers
must share one host and a local durable filesystem. This is not a multi-host
high-availability design or a supported shared-network-filesystem deployment.

PostgreSQL becomes appropriate when multiple application hosts, higher sustained
write concurrency, or managed replication and failover are requirements. That
would be a future storage implementation, not a configuration switch. It must
preserve reservation uniqueness, CAS, fencing, checkpoint durability, atomic
state/result commits, and rollback detection. Moving SQL tables alone would not
replace the current host-local receipt and recovery design.

### Confidentiality, key rotation, and operational boundaries

The existing `security` extra supplies authenticated encryption for state,
message tails, operation payloads, archived concerns, receipts, and backup
exports. Encrypted envelopes are bound to their storage scope, so copying a
payload to another conversation or revision is rejected. This is payload
encryption, not whole-database encryption: identifiers, lifecycle status,
revision counters, and some other operational metadata remain visible in SQLite.
The service and its authorized model providers necessarily process plaintext
messages. Use a private deployment behind TLS ingress and protect the host,
configuration, and provider credentials accordingly.

An active data key encrypts new payloads; historical keys read older ones. The
maintenance utility can re-encrypt stored payloads without changing conversation
revisions or concerns. Keep old keys until retained records, receipts, and
backups using them have been re-encrypted or aged out. Losing a required key can
make retained memory unrecoverable. The separate fingerprint key supports stable
deduplication and integrity comparisons; changing it is not ordinary data-key
rotation, and the current store rejects a mismatched fingerprint key.

Encryption protects confidentiality and detects altered ciphertext. It does not
prove freshness: an old encrypted database remains validly encrypted. State
continuity therefore also depends on the operation ledger and independently
protected recovery evidence described below. No cryptography here protects
against an administrator who can deliberately replace all state and its trusted
recovery evidence. Keep secrets and receipts outside served content and ordinary
logs; never log raw prompts, provider text, references, or credentials.

## Maintenance, recovery, and profile migration

### Recovering state without hiding a rollback

The local `tools/managed_state.py` utility supports health inspection, purge,
encrypted backup and restore, receipt reconciliation, key re-encryption, profile
migration, operation retirement, and signed-token import without model calls.
Store initialization is explicit. A separate establishment marker prevents
ordinary startup from recreating an empty database when an established database
disappears. A running store also detects a missing or replaced database file.
These checks turn accidental state loss into an unavailable service.

A **recovery barrier** is a deliberate hold on serving state until recovery can
establish continuity. The production store writes an encrypted receipt of its
ledger identity and generation before committing each protected transition.
Subsequent access requires the receipt and database to agree. A crash between
receipt persistence and SQLite commit can leave the receipt ahead, so a barrier
may occur even if no client received a newer revision. This conservative choice
prefers investigation to guessing whether a transition was safely acknowledged.

Restoring an encrypted backup starts the database in quarantine. Imagine that
the backup contains revision 8, but revision 9 added a HIGH concern and was
acknowledged afterward. Serving revision 8 would roll safety memory backward,
even though every payload decrypts correctly. Independently retained evidence
of the newer ledger and conversation snapshots must prevent that restore from
being admitted as current.

Reconciliation compares trusted exported receipts with the restored ledger and
conversation state fingerprints, not merely the highest conversation revision.
Operation checkpoints can change without advancing that revision. The current
reconciler requires an exact match and holds on a gap; it does not replay a
journal or rebuild missing transitions automatically. Receipts detect a
continuity problem but do not contain the missing safety memory or provider
answers.

Keep the latest trusted recovery evidence independently of each backup. If the
database and all receipts are rolled back together, their agreement cannot prove
that newer state never existed. Configuration requires separate directories,
but that alone does not establish an independent failure domain. Receipt
protection, backups, restoration evidence, and restore rehearsals are operator
responsibilities. No numeric recovery-point or recovery-time guarantee is
implied by these mechanisms.

Recovery uses an intact authoritative snapshot and its durable operation
checkpoints, or a consistent recoverable backup with trusted continuity evidence.
If those sources cannot establish the missing state, keep the conversation
unavailable. Transcript-only reanalysis would be a separately controlled
reconstruction job with pinned settings, cost approval, provenance, and review;
it is not an automatic capability of the maintenance utility and may produce
different concerns from the original run. Administrative retirement or creation
of a new conversation must make the discontinuity explicit.

### Configuration compatibility and preserved concerns

A stored profile binds the conversation to its policy, actual prompt/configuration
content, model/version settings, window size, history policy, and state schema.
Continuation checks that profile against the running engine. A changed policy
name is not the only incompatibility: changing prompt text under the same name
can also require profile migration. Unsupported storage schemas and unreadable or unknown
concern representations require recovery or review rather than dropping memory.

Profile migration is explicit and requires pending work to finish or be
administratively retired with an attested discontinuity. It preserves the safety
state and completed-turn count while creating a new revision and reference.
For example, moving to a reviewed model configuration after turn 20 must not
erase a HIGH concern or pretend that turn 21 has been assessed. The utility does
not prove that two policies give a category the same meaning. Semantic
compatibility remains a review responsibility; there is no automatic remapping
of obsolete categories into reassuring new defaults. Retention-policy changes
are also not applied silently: the store checks the configured policy identity
and rejects a mismatch at startup.

Increasing the L2 window can require messages the bounded tail no longer holds.
With a ten-message window, the stored tail holds five exchanges. After twelve
completed turns, increasing the window to twenty messages requires ten prior
exchanges; only the newest five are locally available. Migration requires an
operator-attested larger tail whose overlap exactly matches retained messages.
That overlap validates the shared portion, not the authenticity of all earlier
messages. Provenance records the attestation. If the missing context is no longer
available, the larger-window migration remains blocked; the service cannot invent
messages or silently call a shorter history equivalent. A still-supported old
profile may continue, or an explicitly reviewed discontinuity is needed.

### Importing signed-token state

The `import-legacy` maintenance command can move a conversation whose L2 memory
is held in a `tg1` token from `POST /v1/moderate` into the managed store. It is
an administrative capability, off unless `allow_legacy_import` is set. Before
import, stop that conversation's `/v1/moderate` L2 calls and attest the latest
token and matching bounded tail. Otherwise a concurrent stateless call could
create another legitimate successor while the managed store imports an older
branch. The importer checks the signature, compatibility, turn count, required
tail length, and last-exchange digest, and records provenance. A compatible
age-stale token can still carry valid memory.

A valid token signature independently proves neither tenant ownership nor
latestness. Signed tokens do not establish an authoritative association with the
managed tenant, and an older genuine token remains genuine. Ownership, latestness,
and the unverified part of the supplied tail therefore depend on the authorized
operator's attestation. Import cannot repair a compromised signing key; disable
it if that key may be compromised, and turn import off once it is no longer
needed.

Deleting managed content permanently closes signed-token import for the whole
tenant in the current implementation, preventing old tokens from resurrecting
deleted memory. This is deliberately broader than a per-conversation prohibition
and must be considered when sequencing import and deletion.

An imported conversation continues only through the managed routes: sending it
back through `/v1/moderate` would discard the managed continuity guarantee. If
managed admission is stopped, preserve the database, receipts, and checkpoints
for compatible forward repair.

## Assessment and replay compatibility

Managed state changes where memory comes from and when it can advance. The
service still uses the shared delivery-free assessment core. L1 checks the user
message and separately checks the assistant reply with the user message as
context. L2 independently assesses the current exchange and, when triggered,
the conversation window. An L1 block does not suppress the other required checks;
a provider failure can stop execution without supplying a verdict for later
stages. Independence means separate judgments, not simultaneous execution or a
promise that all checks finish despite errors.

The managed execution profile is `managed_bounded_v1`. The store retains at most
`window_size // 2` completed exchanges with absolute turn numbers. At the default
ten-message window, the next assessment receives up to five preceding exchanges
plus the new pair. The core then selects its recent exchange window; the supplied
background and the selected window are related but not identical inputs. Older
tracked concerns survive outside that raw-message tail. Historical flags are
archived separately rather than growing the active snapshot indefinitely;
active safety memory is not discarded to fit a request limit.

This bounded input gives the server a consistent, controlled continuation
history and limits retained raw text and request size. It does not reproduce
the arbitrary full history that `/v1/moderate` accepts. Earlier messages may
affect an L2 per-turn assessment or window background even when the latest
exchange and recent window look identical. A model result can therefore change because the architecture
supplied different context, without any model change or regression.

A meaningful API/replay equivalence comparison must match the exchanged text
and order, initial safety state, policy and prompt versions, model and sampling
configuration, thresholds, history policy, window size, absolute turn positions,
and assessment cadence. Comparisons across models or policies necessarily vary
some of these; declare those differences and keep the
remaining conditions equivalent. Managed cadence is currently one; ordinary
replay may use different settings. Temperature zero helps control sampling but
does not guarantee identical remote provider output across runs.

Use the managed bounded replay helper with pinned adapters to compare accepted
exchange sequences under the same inputs. Its offline equivalence test compares
provider inputs and the user/assistant projections using fake backends. This
isolates architecture and state-transition differences from model variability;
it is not evidence that all real-model runs or full-history profiles are
equivalent. The managed committed concern summary and lifecycle metadata should
also be compared according to their own contract, not assumed byte-identical to
the stateless route's `conversation` projection.

For model-quality comparisons, vary the model while holding the surrounding
inputs and settings fixed. For architecture comparisons, keep the model configuration
fixed, vary the history or state-management profile deliberately, and label the
result as an architecture comparison. Track incomplete assessments and invalid
chains as unavailable coverage rather than counting them as safe answers or
silently dropping them. Timing and cost must include failed attempts and any
explicit uncertain retries.

Stateless-route behavior, replay exports, and earlier recorded results
remain tied to their original profiles. Managed state does not retrospectively
reinterpret them or change their scoring. Keep bounded-profile runs
distinguishable from full-history runs; the API contract's
[relationship to replay](api-contract.md#10-relationship-to-replay)
and existing equivalence tests continue to define the full-history comparison.

## Acceptance scenarios and limits

The offline `test_managed_store.py`, `test_managed_service.py`, and
`test_managed_transport.py` modules exercise creation and independent
conversations; missing, superseded, cross-scope, and conflicting references;
idempotent retries; multiple processes reserving one parent; months of inactivity;
encryption and key rotation; paused L2 failures and preserved checkpoints;
bounded tails; profile migration; signed-token import; revocation, deletion,
retention, and backup quarantine. `test_replay_api_equivalence.py` covers the
stateless route's equivalence contract, and managed tests cover matched bounded
inputs.
These synthetic tests require no paid model calls.

The resulting guarantee is conditional on retained, readable authoritative state
and protected recovery evidence: one accepted exchange can advance a managed
chain at most once, and missing or incompatible memory does not silently become
fresh memory. It does not guarantee exactly-once provider execution, automatic
cross-conversation awareness, recovery from irretrievable loss, automatic semantic
migration, or multi-host availability. A production deployment would still
need the operator's retention approval, TLS ingress, secret management,
independent backups, and restore rehearsal.
