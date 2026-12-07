import { useEffect, useState } from "react";

/** Resolves a preview URL for an attachment part (assistant-ui shim). */
export function useAttachmentSrc(attachment?: { url?: string } | null): string | undefined {
  const [src, setSrc] = useState<string | undefined>(attachment?.url);

  useEffect(() => {
    setSrc(attachment?.url);
  }, [attachment?.url]);

  return src;
}
