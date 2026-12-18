// Both translations contribute to the button width, but only the current one is announced.
export function StableButtonLabel({ label, alternate, active }: {
  label: string;
  alternate: string;
  active: boolean;
}) {
  return (
    <span className="grid">
      <span aria-hidden={active} className={`col-start-1 row-start-1 ${active ? "invisible" : ""}`}>{label}</span>
      <span aria-hidden={!active} className={`col-start-1 row-start-1 ${active ? "" : "invisible"}`}>{alternate}</span>
    </span>
  );
}
