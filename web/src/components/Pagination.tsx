import type { ListPagination, PageLink } from "../contract";
import { PAGE_SIZE_LABEL, PAGE_SIZE_SUBMIT } from "../vocabulary";
import { Button } from "./Button";

type PageInfo = { number: number; pages: number; total: number; size: number };

type PaginationProps = {
  pagination: ListPagination;
  page: PageInfo;
  /** Singular and plural of what the list holds. */
  nouns: [string, string] | string[];
};

function Step({ link }: { link: PageLink }) {
  return link.href
    ? <Button href={link.href}>{link.label}</Button>
    : <Button disabled>{link.label}</Button>;
}

export function Pagination({ pagination, page, nouns }: PaginationProps) {
  if (page.total === 0) return null;
  const first = (page.number - 1) * page.size + 1;
  const last = Math.min(page.number * page.size, page.total);
  const noun = page.total === 1 ? nouns[0] : nouns[1];
  const size = pagination.page_size;
  const sizeId = size ? `op-page-size-${size.action.replace(/\W+/g, "")}` : undefined;
  return (
    <nav className="op-list-pagination" aria-label="Pages">
      <div className="op-pagination-summary">
        <span>{first === last ? first : `${first}–${last}`} of {page.total} {noun}</span>
        <span className="op-visually-hidden">Page {page.number} of {page.pages}</span>
      </div>
      <div className="op-pagination-controls">
        {size && (
          <form className="op-page-size-field" method="get" action={size.action}>
            {size.fields.map((field, index) => (
              <input type="hidden" name={field.name} value={field.value} key={`${field.name}-${index}`} />
            ))}
            <label htmlFor={sizeId}>{PAGE_SIZE_LABEL}</label>
            <select id={sizeId} name={size.name}
              defaultValue={size.options.find((option) => option.selected)?.value}>
              {size.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
            <Button type="submit">{PAGE_SIZE_SUBMIT}</Button>
          </form>
        )}
        <div className="op-pagination-buttons">
          <Step link={pagination.previous} />
          <Step link={pagination.next} />
        </div>
      </div>
    </nav>
  );
}
