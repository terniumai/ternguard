import { type ReactNode, useState } from "react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DataTable } from "../components/DataTable";
import { Disclosure } from "../components/Disclosure";
import { FormActions } from "../components/Field";
import { FormFieldControl } from "../components/FormFieldControl";
import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { PostForm } from "../components/PostForm";
import { Section } from "../components/Section";
import { When } from "../components/When";
import type { AvailabilityRow, ConfigurationView, FormField, HealthRow, ListColumn } from "../contract";
import {
  CORRECT_FIELDS, NEVER_CHECKED, NOT_SAVED, SAVED, STORED_IN, providerKind,
} from "../vocabulary";
import { arrivalBack } from "../navigation";

const RESPONSE_MODEL_HEADING = "response-model-heading";

function healthCell(row: HealthRow, column: ListColumn) {
  switch (column.id) {
    case "provider":
      return <strong>{row.label}</strong>;
    case "used_by":
      return row.used_by;
    case "model":
      return <code>{row.model}</code>;
    case "status":
      return <Badge kind={providerKind(row.status)} label={row.status.label} />;
    case "problem":
      return (
        <>
          {row.problem ?? "—"}
          {row.notes.map((note) => <span className="op-cell-support" key={note}>{note}</span>)}
        </>
      );
    case "checked":
      return row.checked_at ? <When value={row.checked_at} style="relative" /> : NEVER_CHECKED;
    default:
      return null;
  }
}

function availabilityCell(row: AvailabilityRow, column: ListColumn) {
  if (column.id === "provider") return <strong>{row.label}</strong>;
  const state = column.id === "overall" ? row.overall : column.id === "app" ? row.app : row.chat;
  return (
    <>
      <Badge kind={providerKind(state)} label={state.label} />
      {state.detail && <span className="op-cell-support">{state.detail}</span>}
    </>
  );
}

function ProviderHealth({ health, csrf }: { health: ConfigurationView["health"]; csrf: string }) {
  return (
    <Section id={health.id} title={health.title} description={health.description} className="op-config-section">
      {health.message && <Notice>{health.message}</Notice>}
      <div className="op-list-table op-provider-table">
        <DataTable caption={health.title} columns={health.columns} rows={health.rows} rowKey={(row) => row.provider}
          cell={healthCell} />
      </div>
      <PostForm action={health.action} csrf={csrf}>
        <Button size="compact" type="submit">{health.submit}</Button>
      </PostForm>
    </Section>
  );
}

function ResponseModel({ model, children }: { model: ConfigurationView["response_model"]; children: ReactNode }) {
  const { availability } = model;
  return (
    <Card as="article" labelledBy={RESPONSE_MODEL_HEADING} className="op-response-model">
      <div>
        <h3 id={RESPONSE_MODEL_HEADING}>{model.title}</h3>
        <p className="op-muted">{model.description}</p>
      </div>
      {children}
      <Disclosure title={availability.title} framed={false} className="op-provider-availability">
        <p className="op-muted">{availability.description}</p>
        <div className="op-list-table op-provider-table">
          <DataTable caption={availability.title} columns={availability.columns} rows={availability.rows}
            rowKey={(row) => row.provider} cell={availabilityCell} />
        </div>
        {availability.note && <p className="op-muted">{availability.note}</p>}
      </Disclosure>
    </Card>
  );
}

export function ConfigurationScreen({ view, csrf }: { view: ConfigurationView; csrf: string }) {
  const { form } = view;
  const byName = new Map(form.fields.map((field) => [field.name, field]));
  // Fields whose value decides which options another field offers.
  const watched = new Set(form.fields.flatMap((field) =>
    field.options.flatMap((option) => option.show_when ? [option.show_when.field] : [])));
  const [values, setValues] = useState<Record<string, string>>(
    () => Object.fromEntries(form.fields.filter((field) => watched.has(field.name))
      .map((field) => [field.name, field.value])),
  );
  const change = (name: string, value: string) => setValues((current) => ({ ...current, [name]: value }));
  const fieldErrors = form.fields.some((field) => field.error);
  const control = (field: FormField) => (
    <FormFieldControl field={field} key={field.name} values={values}
      onChange={watched.has(field.name) ? change : undefined} />
  );
  return (
    <>
      <PageHeader title={view.title} explainer={view.explainer} back={arrivalBack()}>
        <p className="op-config-storage">
          {STORED_IN} <code>{view.storage.path}</code>. {view.storage.note}
        </p>
      </PageHeader>
      <div className="op-content op-configuration">
        {form.error && <Notice kind="error" title={NOT_SAVED}>{form.error}</Notice>}
        {!form.error && fieldErrors && <Notice kind="error" title={NOT_SAVED}>{CORRECT_FIELDS}</Notice>}
        {view.messages.map((message) => <Notice title={SAVED} key={message}>{message}</Notice>)}
        <ProviderHealth health={view.health} csrf={csrf} />
        <PostForm action={form.action} csrf={csrf} fields={form.hidden} className="op-config-form">
          {view.sections.map((section) => {
            const fields = (
              <div className="op-config-fields" data-columns={section.columns}>
                {section.fields.flatMap((name) => byName.get(name) ?? []).map(control)}
              </div>
            );
            return (
              <Section id={section.id} title={section.title} description={section.description ?? undefined}
                className="op-config-section" key={section.id}>
                {section.id === "models"
                  ? <ResponseModel model={view.response_model}>{fields}</ResponseModel>
                  : <Card>{fields}</Card>}
              </Section>
            );
          })}
          <FormActions>
            <Button variant="primary" type="submit">{form.submit}</Button>
          </FormActions>
        </PostForm>
      </div>
    </>
  );
}
