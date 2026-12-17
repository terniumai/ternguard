import type { FormEvent, ReactNode } from "react";

type PostFormProps = {
  action: string;
  csrf: string;
  fields?: { name: string; value: string }[];
  className?: string;
  onSubmit?: (event: FormEvent<HTMLFormElement>) => void;
  children: ReactNode;
};

/** A native POST form; the shell's CSRF rewriting does not reach React markup, so the token is added here. */
export function PostForm({ action, csrf, fields = [], className, onSubmit, children }: PostFormProps) {
  return (
    <form method="post" action={action} className={className} onSubmit={onSubmit}>
      <input type="hidden" name="_csrf" value={csrf} />
      {fields.map((field, index) => <input type="hidden" name={field.name} value={field.value} key={`${field.name}-${index}`} />)}
      {children}
    </form>
  );
}
