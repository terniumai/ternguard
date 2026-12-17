import { cloneElement, type ReactElement, type ReactNode, useId } from "react";
import { REQUIRED } from "../vocabulary";

type Control = ReactElement<{
  id?: string;
  required?: boolean;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean;
}>;

type FieldProps = {
  /** Text, or text with a timestamp in it. */
  label: ReactNode;
  hint?: string;
  error?: string | null;
  required?: boolean;
  className?: string;
  /** A checkbox: the label sits beside the control instead of above it. */
  check?: boolean;
  /** Shown under the hint and error, outside the label. */
  after?: ReactNode;
  /** One native input, select or textarea. */
  children: Control;
};

/** A label above one native control, with an optional hint and error the control is described by. */
export function Field({ label, hint, error, required, className, check, after, children }: FieldProps) {
  const generated = useId();
  const id = children.props.id ?? generated;
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [children.props["aria-describedby"], hintId, errorId].filter(Boolean).join(" ") || undefined;
  const labelElement = (
    <label className="op-field-label" htmlFor={id}>
      {label}
      {required && <span className="op-field-required" aria-hidden="true"> *</span>}
      {required && <span className="op-visually-hidden"> ({REQUIRED})</span>}
    </label>
  );
  const control = cloneElement(children, {
    id,
    ...(required && { required: true }),
    ...(describedBy && { "aria-describedby": describedBy }),
    ...(error && { "aria-invalid": true }),
  });
  const classes = ["op-field", check && "op-field--check", className].filter(Boolean).join(" ");
  return (
    <div className={classes}>
      {check ? <div className="op-check">{control}{labelElement}</div> : <>{labelElement}{control}</>}
      {hint && <span className="op-field-hint" id={hintId}>{hint}</span>}
      {error && <span className="op-field-error" id={errorId}>{error}</span>}
      {after}
    </div>
  );
}

export function FormActions({ children }: { children: ReactNode }) {
  return <div className="op-form-actions">{children}</div>;
}
