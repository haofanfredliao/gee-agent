import {Fragment, type ReactNode} from 'react';

const INLINE_RE = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`|\[[^\]\n]+?\]\(https?:\/\/[^\s)]+\)|\*[^*\n]+?\*)/g;

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const parts = text.split(INLINE_RE);
  return parts.map((part, idx) => {
    const key = `${keyPrefix}-${idx}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return <strong key={key}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return <code key={key}>{part.slice(1, -1)}</code>;
    }
    if (part.startsWith('[') && part.includes('](') && part.endsWith(')')) {
      const split = part.indexOf('](');
      const label = part.slice(1, split);
      const href = part.slice(split + 2, -1);
      if (/^https?:\/\//i.test(href)) {
        return <a key={key} href={href} target="_blank" rel="noreferrer">{label}</a>;
      }
    }
    if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      return <em key={key}>{part.slice(1, -1)}</em>;
    }
    return <Fragment key={key}>{part}</Fragment>;
  });
}

export function MarkdownText({text, className}: {text: string; className?: string}) {
  const blocks: ReactNode[] = [];
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }

    // Fenced code block
    if (line.trimStart().startsWith('```')) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(<pre key={`code-${i}`} className="md-pre"><code>{codeLines.join('\n')}</code></pre>);
      continue;
    }

    // Heading (# .. ###)
    const heading = line.match(/^\s*(#{1,4})\s+(.+)$/);
    if (heading) {
      const level = heading[1].length;
      const content = renderInline(heading[2].trim(), `h-${i}`);
      blocks.push(
        level <= 2
          ? <h4 key={`h-${i}`} className="md-h">{content}</h4>
          : <h5 key={`h-${i}`} className="md-h md-h-sm">{content}</h5>,
      );
      i++;
      continue;
    }

    // Unordered list
    if (/^\s*[-*•]\s+/.test(line)) {
      const items: ReactNode[] = [];
      const start = i;
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*[-*•]\s+/, '');
        items.push(<li key={`ul-${i}`}>{renderInline(itemText, `uli-${i}`)}</li>);
        i++;
      }
      blocks.push(<ul key={`ul-${start}`} className="md-list">{items}</ul>);
      continue;
    }

    // Ordered list
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: ReactNode[] = [];
      const start = i;
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*\d+[.)]\s+/, '');
        items.push(<li key={`ol-${i}`}>{renderInline(itemText, `oli-${i}`)}</li>);
        i++;
      }
      blocks.push(<ol key={`ol-${start}`} className="md-list">{items}</ol>);
      continue;
    }

    // Paragraph (group consecutive plain lines)
    const paraLines: string[] = [];
    const start = i;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trimStart().startsWith('```') &&
      !/^\s*(#{1,4})\s+/.test(lines[i]) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={`p-${start}`} className="md-p">
        {paraLines.map((pl, pIdx) => (
          <Fragment key={`pl-${start}-${pIdx}`}>
            {pIdx > 0 && <br />}
            {renderInline(pl, `p-${start}-${pIdx}`)}
          </Fragment>
        ))}
      </p>,
    );
  }

  return <div className={className}>{blocks}</div>;
}
