import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import type { MessageView } from "../contract";
import { HOME_BACK, previousPage } from "../navigation";
import { REQUEST_FAILED } from "../vocabulary";

export function MessagePage({ view }: { view: MessageView }) {
  return (
    <>
      {/* A failed form post returns to the form; an unknown address to Get started. */}
      <PageHeader title={view.title} back={view.back ?? previousPage() ?? HOME_BACK} />
      <div className="op-content">
        <div className="op-message">
          {view.tone === "error"
            ? <Notice kind="error" title={REQUEST_FAILED}>{view.sentences.join(" ")}</Notice>
            : view.sentences.map((sentence, index) => <p key={index}>{sentence}</p>)}
          {view.details.length > 0 && (
            <dl className="op-message-details">
              {view.details.map((detail) => (
                <div key={detail.label}>
                  <dt>{detail.label}</dt>
                  <dd><code>{detail.value}</code></dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </div>
    </>
  );
}
