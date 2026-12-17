import type { AriaAttributes, MouseEventHandler, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary";
/** Compact keeps a primary button at body size. Dense also reduces desktop height. */
export type ButtonSize = "default" | "compact" | "dense";

type CommonProps = Pick<AriaAttributes, "aria-label" | "aria-describedby" | "aria-busy" | "aria-controls" | "aria-expanded"> & {
  children: ReactNode;
  variant?: ButtonVariant;
  size?: ButtonSize;
};

type ButtonProps = CommonProps & (
  | { href: string; type?: never; disabled?: never; onClick?: never }
  | {
    href?: undefined;
    type?: "button" | "submit" | "reset";
    disabled?: boolean;
    onClick?: MouseEventHandler<HTMLButtonElement>;
  }
);

export function buttonClass(variant: ButtonVariant = "secondary", size: ButtonSize = "default"): string {
  return ["op-button", variant !== "secondary" && `op-button--${variant}`, size !== "default" && `op-button--${size}`]
    .filter(Boolean).join(" ");
}

/** A button, or a link styled as one when `href` is given. */
export function Button({ children, variant, size, href, type = "button", disabled, onClick, ...aria }: ButtonProps) {
  const className = buttonClass(variant, size);
  if (href !== undefined) return <a className={className} href={href} {...aria}>{children}</a>;
  return (
    <button className={className} type={type} disabled={disabled} onClick={onClick} {...aria}>
      {children}
    </button>
  );
}
