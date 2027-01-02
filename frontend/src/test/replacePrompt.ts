import userEvent from "@testing-library/user-event";

export async function replacePrompt(editor: HTMLElement, text: string) {
  const user = userEvent.setup({ delay: null });
  await user.click(editor);
  const range = document.createRange();
  range.selectNodeContents(editor);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  await user.keyboard(text);
}
