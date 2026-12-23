import type { ComponentPropsWithoutRef } from 'react';
import ReactMarkdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

type EvolutionMarkdownProps = {
  content: string;
  compact?: boolean;
  className?: string;
};

type MarkdownCodeProps = ComponentPropsWithoutRef<'code'> & {
  inline?: boolean;
};

const markdownComponents: Components = {
  table({ children, ...rest }) {
    return (
      <div className="evo-md-table-wrap">
        <table className="evo-md-table" {...rest}>
          {children}
        </table>
      </div>
    );
  },
  blockquote({ children, ...rest }) {
    return (
      <blockquote className="evo-md-quote" {...rest}>
        {children}
      </blockquote>
    );
  },
  code({ className, children, inline: _inline, ...rest }: MarkdownCodeProps) {
    const isBlock = Boolean(className && className.includes('language-'));
    if (isBlock) {
      return (
        <code className={`evo-md-code-block ${className ?? ''}`.trim()} {...rest}>
          {children}
        </code>
      );
    }
    return (
      <code className="evo-md-inline-code" {...rest}>
        {children}
      </code>
    );
  },
  a({ children, href, ...rest }) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer" className="evo-md-link" {...rest}>
        {children}
      </a>
    );
  },
};

/**
 * 暗色 AI 观测台专用 Markdown（含 GFM 表格）渲染器，包裹横向滚动表格容器并安全处理外链。
 */
export function EvolutionMarkdown({ content, compact = false, className }: EvolutionMarkdownProps) {
  const classes = ['evo-md', compact ? 'evo-md-compact' : '', className ?? '']
    .filter(Boolean)
    .join(' ');

  return (
    <div className={classes}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
        {content}
      </ReactMarkdown>
    </div>
  );
}
