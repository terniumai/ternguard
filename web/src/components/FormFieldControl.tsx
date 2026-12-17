import { Fragment, type ReactNode } from "react";
import type { FieldHelp, FormField, FormOption } from "../contract";
import { CONSTANT, WHY_THIS_MATTERS } from "../vocabulary";
import { Disclosure } from "./Disclosure";
import { Field } from "./Field";

type FormFieldControlProps = {
  field: FormField;
  className?: string;
  /** Called with the new value; fields that others depend on report here. */
  onChange?: (name: string, value: string) => void;
  /** The form's current values, for options offered only while another field holds a value. */
  values?: Record<string, string>;
  /** Shown under the field, above its help. */
  after?: ReactNode;
};

function Help({ help }: { help: FieldHelp }) {
  return (
    <Disclosure title={WHY_THIS_MATTERS} framed={false} className="op-field-help">
      <p>
        {help.parts.map((part, index) => "code" in part
          ? <code key={index}>{part.code}</code>
          : <Fragment key={index}>{part.text}</Fragment>)}
        {" "}{CONSTANT}: <code>{help.constant}</code>.
      </p>
    </Disclosure>
  );
}

function optionElement(option: FormOption) {
  return <option value={option.value} disabled={option.disabled} key={option.value}>{option.label}</option>;
}

/** Options in order; those naming a group sit together under it, where its first member appears. */
function optionElements(options: FormOption[]): ReactNode[] {
  const entries: (FormOption | { group: string; members: FormOption[] })[] = [];
  const groups = new Map<string, FormOption[]>();
  for (const option of options) {
    if (!option.group) {
      entries.push(option);
    } else if (groups.has(option.group)) {
      groups.get(option.group)!.push(option);
    } else {
      groups.set(option.group, [option]);
      entries.push({ group: option.group, members: groups.get(option.group)! });
    }
  }
  return entries.map((entry) => "members" in entry
    ? <optgroup label={entry.group} key={`group:${entry.group}`}>{entry.members.map(optionElement)}</optgroup>
    : optionElement(entry));
}

/** One server-defined field as its native control; uncontrolled, so the browser posts what the operator typed. */
export function FormFieldControl({ field, className, onChange, values = {}, after }: FormFieldControlProps) {
  const change = onChange
    ? (event: { target: { value: string } }) => onChange(field.name, event.target.value)
    : undefined;
  const extra = after || field.help ? <>{after}{field.help && <Help help={field.help} />}</> : undefined;
  const common = { label: field.label, hint: field.hint ?? undefined, error: field.error, required: field.required,
    className, after: extra };
  if (field.kind === "checkbox") {
    return (
      <Field {...common} check>
        <input type="checkbox" name={field.name} value="1" defaultChecked={field.value === "1"} />
      </Field>
    );
  }
  if (field.kind === "select") {
    const offered = field.options.filter((option) =>
      !option.show_when || option.show_when.values.includes(values[option.show_when.field] ?? ""));
    const dependent = field.options.some((option) => option.show_when);
    const kept = offered.some((option) => option.value === field.value && !option.disabled);
    return (
      <Field {...common}>
        {/* Re-mounted when its options change, so a choice no longer offered is cleared. */}
        <select name={field.name} defaultValue={!dependent || kept ? field.value : ""} onChange={change}
          key={dependent ? offered.map((option) => option.value).join("\n") : undefined}>
          {optionElements(offered)}
        </select>
      </Field>
    );
  }
  const input = { name: field.name, defaultValue: field.value, onChange: change };
  return (
    <Field {...common}>
      {field.kind === "textarea"
        ? <textarea {...input} rows={24} spellCheck={false} />
        : field.kind === "number"
          ? <input type="number" min={field.min} step={1} {...input} />
          : <input type="text" {...input} />}
    </Field>
  );
}
