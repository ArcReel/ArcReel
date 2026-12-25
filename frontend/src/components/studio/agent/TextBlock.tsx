import { memo } from "react";
import { StreamMarkdown } from "./model/StreamMarkdown";


interface TextBlockProps {
  text?: string;
  size?: "default" | "compact";
  streaming?: boolean;
}

export const TextBlock = memo(function TextBlock({ text, size, streaming = false }: TextBlockProps) {
  if (!text) {
    return null;
  }

  return <StreamMarkdown content={text} size={size} streaming={streaming} />;
});
