import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

export function AssetFilter({ label, value, items, onChange }: {
  label: string;
  value: string;
  items: { value: string; label: string }[];
  onChange: (value: string) => void;
}) {
  return (
    <Select items={items} value={value} onValueChange={next => { if (next !== null) onChange(next); }}>
      <SelectTrigger aria-label={label} className="max-w-full bg-card/60">
        <SelectValue />
      </SelectTrigger>
      <SelectContent align="start" alignItemWithTrigger={false} className="sg-popup w-max max-w-[min(24rem,var(--available-width))] p-1 animate-none!">
        {items.map(item => (
          <SelectItem key={item.value} value={item.value}>
            <span className="truncate">{item.label}</span>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
