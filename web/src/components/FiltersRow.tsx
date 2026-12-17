import type { FilterControl, ListFilters } from "../contract";
import { Button } from "./Button";
import { Disclosure } from "./Disclosure";

function FilterField({ control }: { control: FilterControl }) {
  if (control.kind === "checkboxes") {
    return (
      <fieldset className="op-field op-filter-checks">
        <legend className="op-field-label">{control.label}</legend>
        <div>
          {control.options.length === 0 && <span>None recorded</span>}
          {control.options.map((option) => (
            <label key={option.value}>
              <input type="checkbox" name={control.name} value={option.value} defaultChecked={option.selected} />
              <span>{option.label}</span>
            </label>
          ))}
        </div>
      </fieldset>
    );
  }
  if (control.kind === "select") {
    return (
      <label className="op-field">
        <span className="op-field-label">{control.label}</span>
        <select name={control.name} defaultValue={control.value}>
          {control.options.map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      </label>
    );
  }
  if (control.kind === "combobox") {
    const list = `op-filter-${control.name}-options`;
    return (
      <label className="op-field">
        <span className="op-field-label">{control.label}</span>
        <input type="text" name={control.name} defaultValue={control.value} list={list} autoComplete="off"
          placeholder={control.placeholder ?? undefined} />
        <datalist id={list}>
          {control.options.map((option) => <option key={option.value} value={option.value} />)}
        </datalist>
      </label>
    );
  }
  return (
    <label className="op-field">
      <span className="op-field-label">{control.label}</span>
      <input type={control.kind} name={control.name} defaultValue={control.value}
        placeholder={control.placeholder ?? undefined} />
    </label>
  );
}

type FiltersRowProps = {
  filters: ListFilters;
  /** Names the search landmark; set it when a page has more than one filter form. */
  label?: string;
  submitLabel?: string;
};

export function FiltersRow({ filters, label = "Filters", submitLabel = "Apply filters" }: FiltersRowProps) {
  const hidden = filters.controls.filter((control) => control.kind === "hidden");
  const shown = filters.controls.filter((control) => control.kind !== "hidden");
  const primary = shown.filter((control) => !control.advanced);
  const advanced = shown.filter((control) => control.advanced);
  return (
    <div className="op-filters-row">
      <form className="op-filters" method="get" action={filters.action} role="search" aria-label={label}>
        {hidden.map((control) => (
          <input type="hidden" name={control.name} value={control.value} key={control.name} />
        ))}
        <div className="op-filter-bar" data-fields={primary.length}>
          {primary.map((control) => <FilterField key={control.name} control={control} />)}
          <Button type="submit">{submitLabel}</Button>
        </div>
        {advanced.length > 0 && (
          <Disclosure title="More filters" className="op-filter-more" framed={false} open={filters.open}>
            <div className="op-filter-controls">
              {advanced.map((control) => <FilterField key={control.name} control={control} />)}
            </div>
          </Disclosure>
        )}
      </form>
      {filters.chips.length > 0 && (
        <nav aria-label="Active filters" className="op-filter-chips">
          {filters.chips.map((chip) => (
            <a className="op-filter-chip" href={chip.href} key={`${chip.label}-${chip.href}`}
              aria-label={`Remove ${chip.label} filter`}>{chip.label} <span aria-hidden="true">×</span></a>
          ))}
          {filters.clear_href && <a className="op-link" href={filters.clear_href}>Clear filters</a>}
        </nav>
      )}
    </div>
  );
}
