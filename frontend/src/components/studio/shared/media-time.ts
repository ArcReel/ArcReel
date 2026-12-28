export function mediaSeconds(value: number) {
  return value.toFixed(2).replace(/(\.\d)0$/, "$1") + "s";
}
