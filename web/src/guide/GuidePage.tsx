import { type ReactNode, createElement } from "react";
import { CodeBlock } from "../components/CodeBlock";
import { PageHeader } from "../components/PageHeader";
import { TableFrame } from "../components/TableFrame";
import type { GuideBlock, GuideInline, GuideView } from "../contract";
import { HOME_BACK, previousPage } from "../navigation";

function Inlines({ nodes }: { nodes: GuideInline[] | undefined }) {
  return <>{(nodes ?? []).map((node, index) => <Inline key={index} node={node} />)}</>;
}

function Inline({ node }: { node: GuideInline }): ReactNode {
  switch (node.type) {
    case "code":
      return <code>{node.text}</code>;
    case "strong":
      return <strong><Inlines nodes={node.content} /></strong>;
    case "em":
      return <em><Inlines nodes={node.content} /></em>;
    case "link":
      return <a className="op-link" href={node.href}><Inlines nodes={node.content} /></a>;
    case "break":
      return <br />;
    default:
      return node.text ?? null;
  }
}

function text(nodes: GuideInline[] | undefined): string {
  return (nodes ?? []).map((node) => node.content ? text(node.content) : node.text ?? "").join("");
}

function Blocks({ blocks, tight = false }: { blocks: GuideBlock[] | undefined; tight?: boolean }) {
  // A table is named by the heading above it.
  let section = "";
  return (
    <>
      {(blocks ?? []).map((block, index) => {
        if (block.type === "heading") section = text(block.content);
        return <Block key={index} block={block} tight={tight} section={section} />;
      })}
    </>
  );
}

function aligned(align: (string | null)[] | undefined, index: number) {
  const value = align?.[index];
  return value ? `op-guide-align-${value}` : undefined;
}

function Block({ block, tight, section }: { block: GuideBlock; tight: boolean; section: string }): ReactNode {
  switch (block.type) {
    case "heading":
      // The page title is the only h1.
      return createElement(`h${Math.min(Math.max(block.level ?? 2, 2), 6)}`, { id: block.id },
        <Inlines nodes={block.content} />);
    case "paragraph":
      return tight ? <Inlines nodes={block.content} /> : <p><Inlines nodes={block.content} /></p>;
    case "code":
      return <CodeBlock code={block.text ?? ""} />;
    case "list": {
      const items = (block.items ?? []).map((item, index) => (
        <li key={index}><Blocks blocks={item} tight={block.tight} /></li>
      ));
      return block.ordered
        ? <ol start={block.start ?? undefined}>{items}</ol>
        : <ul>{items}</ul>;
    }
    case "table":
      return (
        <TableFrame label={section || text(block.head?.[0])}>
          <thead>
            <tr>
              {(block.head ?? []).map((cell, index) => (
                <th key={index} scope="col" className={aligned(block.align, index)}><Inlines nodes={cell} /></th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(block.rows ?? []).map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, index) => (
                  <td key={index} className={aligned(block.align, index)}><Inlines nodes={cell} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </TableFrame>
      );
    case "quote":
      return <blockquote><Blocks blocks={block.blocks} /></blockquote>;
    case "details":
      return (
        <details>
          <summary><Inlines nodes={block.summary} /></summary>
          <Blocks blocks={block.blocks} />
        </details>
      );
    case "rule":
      return <hr />;
    default:
      return null;
  }
}

export function GuidePage({ view }: { view: GuideView }) {
  return (
    <>
      <PageHeader title={view.title} back={previousPage() ?? HOME_BACK}>
        <p className="op-guide-path"><code>{view.path}</code></p>
      </PageHeader>
      <article className="op-guide">
        <Blocks blocks={view.blocks} />
      </article>
    </>
  );
}
