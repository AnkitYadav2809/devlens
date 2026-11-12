// Renders sanitized text with the Privacy Gateway's <ENTITY> placeholders highlighted.
const PLACEHOLDER = /(<[A-Z][A-Z0-9_]*>)/g;

export default function Redacted({ text }: { text: string }) {
  return (
    <>
      {text.split(PLACEHOLDER).map((part, i) =>
        i % 2 === 1 ? (
          <mark key={i} className="redaction" title="Redacted by the Privacy Gateway">
            {part}
          </mark>
        ) : (
          part
        ),
      )}
    </>
  );
}
