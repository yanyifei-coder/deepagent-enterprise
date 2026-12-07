import { useCallback, useState } from "react";

/** Copy text to the clipboard with a transient "copied" flag (assistant-ui shim). */
export function useCopyToClipboard() {
  const [isCopied, setIsCopied] = useState(false);

  const copyToClipboard = useCallback(async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setIsCopied(true);
      window.setTimeout(() => setIsCopied(false), 1500);
      return true;
    } catch {
      return false;
    }
  }, []);

  return { isCopied, copyToClipboard };
}
