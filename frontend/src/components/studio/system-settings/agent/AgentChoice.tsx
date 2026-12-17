import { useId } from "react";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

interface ChoiceProps {
  label: string;
  value: string;
  items: { value: string; label: string }[];
  onChange: (value: string) => void;
  disabled?: boolean;
  inline?: boolean;
}

export function AgentChoice({ label, value, items, onChange, disabled, inline }: ChoiceProps) {
  const id = useId();
  return (
    <div className={inline ? "flex min-w-0 items-center gap-2" : "flex min-w-0 flex-col gap-1.5"}>
      <label className="shrink-0 text-sm font-medium" htmlFor={id}>{label}</label>
      <Select items={items} value={value} disabled={disabled}
        onValueChange={(next) => { if (next !== null) onChange(next); }}>
        <SelectTrigger id={id} className={inline ? "w-44 min-w-0" : "w-full min-w-0"}><SelectValue /></SelectTrigger>
        <SelectContent>
          {items.map((item) => <SelectItem key={item.value} value={item.value}>{item.label}</SelectItem>)}
        </SelectContent>
      </Select>
    </div>
  );
}
