import { Badge, type BadgeKind } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CodeBlock } from "../components/CodeBlock";
import { Disclosure } from "../components/Disclosure";
import { PageHeader } from "../components/PageHeader";
import type { IntegrateCheck, IntegrateView, Link, PolicySetList } from "../contract";
import { arrivalBack } from "../navigation";

export type CheckState =
  | { status: "idle" }
  | { status: "checking" }
  | { status: "checked"; result: IntegrateCheck }
  | { status: "failed" };

export type IntegrateScreenProps = {
  view: IntegrateView;
  check: CheckState;
  onCheck?: () => void;
};

function status(check: CheckState): { label: string; detail?: string; kind: BadgeKind } {
  switch (check.status) {
    case "idle":
      return { label: "Not checked yet", kind: "neutral" };
    case "checking":
      return { label: "Checking", kind: "neutral" };
    case "failed":
      return { label: "Not checked", detail: "The dashboard could not run the check. Try again.", kind: "neutral" };
    case "checked":
      return {
        label: check.result.label,
        detail: check.result.detail,
        kind: check.result.state === "key_accepted" ? "clear" : "incomplete",
      };
  }
}

function GuideLink({ link }: { link: Link }) {
  return <a className="op-link" href={link.href}>{link.label}</a>;
}

function PolicySets({ sets }: { sets: PolicySetList }) {
  return (
    <>
      <p className="op-muted">{sets.note}</p>
      <ul className="op-policy-sets">
        {sets.items.map((set) => (
          <li key={set.id}>
            <strong>{set.label} <code>{set.id}</code></strong>
            <dl className="op-integrate-pairs">
              {set.components.map((component) => (
                <div key={component.id}>
                  <dt>{component.label}</dt>
                  <dd><code>{component.policy}</code></dd>
                </div>
              ))}
            </dl>
          </li>
        ))}
      </ul>
    </>
  );
}

export function IntegrateScreen({ view, check, onCheck }: IntegrateScreenProps) {
  const { connection, links, quick_start: quickStart } = view;
  const now = status(check);
  const result = check.status === "checked" ? check.result : null;
  const checking = check.status === "checking";
  return (
    <>
      <PageHeader title={view.title} explainer={view.explainer} back={arrivalBack()} />
      <div className="op-content op-start op-integrate">
        <Card title="Quick start" labelledBy="integrate-quick-start">
          {quickStart.installed ? (
            <p>Save your <code>OPENROUTER_API_KEY</code> and <code>ANTHROPIC_API_KEY</code> with <code>ternguard setup</code>.</p>
          ) : (
            <p>
              In your ternguard checkout, install ternguard in <code>.venv</code> and set <code>ANTHROPIC_API_KEY</code>
              {" "}and either <code>OPENROUTER_API_KEY</code> or <code>TOGETHER_API_KEY</code> in <code>.env</code>.
            </p>
          )}
          <p><GuideLink link={links.setup} /></p>
          <ol className="op-integrate-steps">
            <li>
              <h3>Start the moderation API</h3>
              {quickStart.installed ? (
                <p>
                  Run this in a new terminal. It saves missing ternguard keys in your keys file;
                  {" "}<code>ternguard info</code> shows where.
                </p>
              ) : (
                <p>To start a local API, run this from the repository root. It fills in missing ternguard keys in <code>.env</code>.</p>
              )}
              <CodeBlock code={quickStart.start} />
            </li>
            <li>
              <h3>{quickStart.installed ? "Check that it is running" : "Send a test exchange"}</h3>
              <p>
                {quickStart.installed
                  ? "With the API running, open a second terminal."
                  : "With the API running, open a second terminal in the repository root."}
              </p>
              <CodeBlock code={quickStart.verify} />
              {quickStart.installed ? (
                <p className="op-muted">Look for <code>"status": "ok"</code>. No provider is called.</p>
              ) : (
                <p className="op-muted">Look for <code>status: ok</code>. This sends a sample exchange to your configured providers.</p>
              )}
            </li>
            <li>
              <h3>Connect your backend</h3>
              <p>
                Send each user message and draft reply to <code>POST /v1/moderate</code> at the address the API prints, using
                {" "}<code>{connection.key.setting}</code> as a Bearer token. Use the findings to decide what to deliver
                and save the assessed exchange and returned state token for the next request.
              </p>
              <ul className="op-integrate-links">
                {[links.integration, links.api, links.example].map((link) => (
                  <li key={link.href}><GuideLink link={link} /></li>
                ))}
              </ul>
            </li>
          </ol>
        </Card>

        <Disclosure title="Connection troubleshooting">
          <div className="op-integrate-detail">
            <p>Check that the dashboard can reach the API and that its client key is accepted.</p>
            <div className="op-integrate-status">
              <Button onClick={onCheck} disabled={checking}>{checking ? "Checking" : "Check connection"}</Button>
              <Badge kind={now.kind} label={now.label} />
              {now.detail && <p>{now.detail}</p>}
            </div>
            <dl className="op-integrate-pairs">
              <div><dt>Dashboard API address</dt><dd><code>{connection.probe_address}</code></dd></div>
              {connection.local_address !== connection.probe_address && (
                <div><dt>Local quick-start address</dt><dd><code>{connection.local_address}</code></dd></div>
              )}
              <div>
                <dt>Dashboard client key <code>{connection.key.setting}</code></dt>
                <dd>{connection.key.configured ? "Configured" : "Not configured"}</dd>
              </div>
              {result?.api_version && <div><dt>API version</dt><dd>{result.api_version}</dd></div>}
            </dl>
            <p><GuideLink link={links.errors} /></p>
          </div>
        </Disclosure>

        <Disclosure title="Docker and deployment">
          <p><GuideLink link={links.deployment} /></p>
        </Disclosure>

        <Disclosure title="Policies">
          <div className="op-integrate-detail">
            <PolicySets sets={result?.policies ?? view.policies} />
            <ul className="op-integrate-links">
              {[links.policies, links.categories].map((link) => (
                <li key={link.href}><GuideLink link={link} /></li>
              ))}
            </ul>
          </div>
        </Disclosure>

        <p className="op-visually-hidden" role="status" aria-live="polite">
          {check.status === "idle" ? "" : `Connection: ${now.label}.`}
        </p>
      </div>
    </>
  );
}
