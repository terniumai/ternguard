import { useState } from "react";
import { Button } from "./Button";

export function CodeBlock({ code }: { code: string }) {
  const [message, setMessage] = useState("");

  async function copy() {
    setMessage("");
    try {
      await navigator.clipboard.writeText(code);
      setMessage("Copied");
    } catch {
      setMessage("Could not copy. Select the code to copy it manually.");
    }
  }

  return (
    <div className="op-code-block">
      <pre><code>{code}</code></pre>
      <div className="op-code-block-actions">
        <Button onClick={copy}>Copy code</Button>
        <span role="status">{message}</span>
      </div>
    </div>
  );
}
