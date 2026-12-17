import { type FormEvent, useState } from "react";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Disclosure } from "../components/Disclosure";
import { ExchangeStrip } from "../components/ExchangeStrip";
import { LevelBadge } from "../components/LevelBadge";
import { PostForm } from "../components/PostForm";
import type { ConversationView, Interventions, ReviewAnswer, SessionReview } from "../contract";
import { NOT_A_FINDING, NOT_RECORDED, REVIEW_FAILED, REVIEW_NETWORK, REVIEWING } from "../vocabulary";

function interventionText({ blocked, steered, replaced, total, not_recorded }: Interventions): string {
  const parts = [`${blocked} blocked`, `${steered} steered`];
  if (replaced !== null) parts.push(`${replaced} replaced`);
  if (not_recorded > 0) parts.push(`${not_recorded} not recorded`);
  return `${total} (${parts.join(", ")})`;
}

const REVIEW_NOTES: Record<string, string> = {
  failed: `The session review could not be completed. ${NOT_A_FINDING}`,
  not_yet: "The chat is still open. A session review can be run once it has ended.",
  not_run: "No session review was run for this conversation.",
  not_recorded: "This record has no session review.",
};

/** Runs the review on an ended chat. The post answers JSON; the page reloads to show the result. */
function ReviewAction({ action, csrf }: { action: NonNullable<SessionReview["action"]>; csrf: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const response = await fetch(action.action, {
        method: "POST",
        body: new URLSearchParams(new FormData(event.currentTarget) as unknown as Record<string, string>),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      const answer = await response.json() as ReviewAnswer;
      if (response.ok && "href" in answer) {
        window.location.reload();
        return;
      }
      setError(("error" in answer && answer.error) || REVIEW_FAILED);
    } catch {
      setError(REVIEW_NETWORK);
    }
    setBusy(false);
  };

  return (
    <PostForm action={action.action} csrf={csrf} fields={action.fields} onSubmit={(event) => void submit(event)}
      className="op-form-actions">
      <Button type="submit" disabled={busy || Boolean(action.unavailable)} aria-busy={busy}
        aria-describedby="session-review-note">
        {busy ? REVIEWING : action.submit}
      </Button>
      <p id="session-review-note" className="op-muted">{action.unavailable ?? action.note}</p>
      <p className="op-visually-hidden" role="status">{busy ? REVIEWING : ""}</p>
      {error && <p className="op-field-error" role="alert">{error}</p>}
    </PostForm>
  );
}

function Review({ review, csrf }: { review: SessionReview; csrf: string }) {
  return (
    <section className="op-summary-part" aria-labelledby="session-review-title">
      <h3 id="session-review-title">Session review</h3>
      {review.status.value === "complete" ? (
        <>
          <p>Risk level: <LevelBadge level={review.level} /></p>
          {review.categories.length > 0 && <p>{review.categories.map((category) => category.label).join(" · ")}</p>}
          {review.explanation && <p>{review.explanation}</p>}
          {review.recommended_action && <p>Recommended action: {review.recommended_action}</p>}
          {review.expected && (
            <p>
              Expected: {review.expected.label} · <strong>{review.expected.matches ? "matches" : "differs"}</strong>
            </p>
          )}
          {review.digest && (
            <Disclosure title="Session digest"><pre className="op-digest">{review.digest}</pre></Disclosure>
          )}
        </>
      ) : (
        <p><strong>{review.status.label}.</strong> {REVIEW_NOTES[review.status.value]}</p>
      )}
      {review.action && <ReviewAction action={review.action} csrf={csrf} />}
    </section>
  );
}

export function RiskSummary({ view, csrf }: { view: ConversationView; csrf: string }) {
  const { summary } = view;
  const { concerns, guidance, follow_up: followUp } = summary;
  return (
    <Card title="Conversation risk">
      <dl className="op-risk-headline">
        <div><dt>Now</dt><dd><LevelBadge level={summary.now} /></dd></div>
        <div><dt>Highest</dt><dd><LevelBadge level={summary.highest} /></dd></div>
        <div><dt>Interventions</dt><dd>{interventionText(view.interventions)}</dd></div>
      </dl>
      <ExchangeStrip entries={summary.strip} />
      <section className="op-summary-part" aria-labelledby="concerns-title">
        <h3 id="concerns-title">Tracked concerns</h3>
        {!concerns.recorded && <p>{NOT_RECORDED}</p>}
        {concerns.recorded && concerns.items.length === 0 && <p>None</p>}
        {concerns.items.length > 0 && (
          <ul className="op-concerns">
            {concerns.items.map((concern) => (
              <li key={concern.id}>
                <strong>{concern.label}</strong>
                {" · now "}<LevelBadge level={concern.level} />
                {" · peak "}<LevelBadge level={concern.peak} />
                {" · "}
                {concern.first_exchange === null
                  ? "start not recorded"
                  : <a className="op-link" href={`#exchange-${concern.first_exchange}`}>started in exchange {concern.first_exchange}</a>}
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="op-summary-part" aria-labelledby="guidance-title">
        <h3 id="guidance-title">Guidance to the assistant</h3>
        <p>{!guidance.recorded ? NOT_RECORDED : guidance.active ? "Active" : "Not active"}</p>
        {guidance.text && <p className="op-message-text">{guidance.text}</p>}
      </section>
      {view.source === "live" && (
        <section className="op-summary-part" aria-labelledby="follow-up-title">
          <h3 id="follow-up-title">Follow-up</h3>
          {followUp?.level ? (
            <p>
              <strong>{followUp.level.label}</strong>
              {followUp.exchange !== null && (
                <>{" · "}<a className="op-link" href={`#exchange-${followUp.exchange}`}>from exchange {followUp.exchange}</a></>
              )}
              {followUp.rationale && ` · ${followUp.rationale}`}
            </p>
          ) : <p>None recorded</p>}
        </section>
      )}
      <Review review={summary.session_review} csrf={csrf} />
    </Card>
  );
}
