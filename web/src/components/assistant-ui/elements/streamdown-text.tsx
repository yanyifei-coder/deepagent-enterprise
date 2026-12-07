"use client";

import {
  StreamdownTextPrimitive,
} from "@assistant-ui/react-streamdown";
import { code } from "@streamdown/code";
import { math } from "@streamdown/math";
import { mermaid } from "@streamdown/mermaid";
import { cjk } from "@streamdown/cjk";
import "katex/dist/katex.min.css";
import { type FC } from "react";

/**
 * Streamdown renderer: block-based incremental parsing, Shiki code
 * highlighting, KaTeX math, Mermaid diagrams, CJK optimization, and
 * remend auto-completion of half-written markdown during streaming.
 */
const StreamdownText: FC = () => (
  <StreamdownTextPrimitive
    plugins={{ code, math, mermaid, cjk }}
    shikiTheme={["github-light", "github-dark"]}
    defer
    smooth={{
      drainMs: 250,
      maxCharIntervalMs: 5,
      minCommitMs: 50,
    }}
    caret="block"
    className="aui-md"
  />
);

export default StreamdownText;
