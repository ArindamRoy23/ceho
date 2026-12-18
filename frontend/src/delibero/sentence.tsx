import { memo, type ReactNode } from "react";
import {
  autoUpdate,
  flip,
  inline,
  offset,
  shift,
  size,
  useClick,
  useDismiss,
  useFloating,
  useHover,
  useInteractions,
  useRole,
} from "@floating-ui/react";
import Markdown from "react-markdown";
import { Evidence, type SourceContext } from "./evidence";
import { speakerName, type Sentence } from "./report";

type Props = {
  source: SourceContext;
  sentence: Sentence;
  open: boolean;
  setActive: (id: string | null) => void;
};

function useCitationPopup({ open, sentence, setActive }: Props) {
  const { refs, floatingStyles, context } = useFloating({
    open,
    onOpenChange(next) {
      if (next) setActive(sentence.id);
      else if (open) setActive(null);
    },
    placement: "top-start",
    middleware: [
      inline(),
      offset(8),
      flip({ padding: 12 }),
      shift({ padding: 12 }),
      size({
        padding: 12,
        apply({ availableHeight, elements }) {
          elements.floating.style.setProperty("--space", availableHeight + "px");
        },
      }),
    ],
    whileElementsMounted: autoUpdate,
  });
  const { getReferenceProps, getFloatingProps } = useInteractions([
    useHover(context, { mouseOnly: true, delay: { open: 200, close: 350 } }),
    useClick(context, { toggle: false }),
    useDismiss(context),
    useRole(context, { role: "dialog" }),
  ]);
  return { refs, floatingStyles, getReferenceProps, getFloatingProps };
}

export const SentenceText = memo(function SentenceText(props: Props) {
  const { source, sentence, open, setActive } = props;
  const { refs, floatingStyles, getReferenceProps, getFloatingProps } = useCitationPopup(props);
  const heading = sentence.markdown.match(/^#{1,6}\s+/);
  const prose = sentence.markdown.slice(heading?.[0].length ?? 0);
  return (
    <div
      className="sentence-wrap"
      onBlur={(event) => {
        const target = event.relatedTarget;
        if (open && target instanceof Node && !event.currentTarget.contains(target))
          setActive(null);
      }}
    >
      <Wrapper heading={!!heading}>
        <span
          ref={refs.setReference}
          {...getReferenceProps({
            role: "button",
            tabIndex: 0,
            onFocus: () => setActive(sentence.id),
          })}
          className="sentence"
        >
          <Prose text={prose} names={source.names} />
          {sentence.citations.length > 0 && (
            <sup aria-hidden="true">
              {sentence.citations.map((id) => source.numbers.get(id)).join(", ")}
            </sup>
          )}
        </span>
      </Wrapper>{" "}
      {open && (
        <div
          ref={refs.setFloating}
          style={floatingStyles}
          {...getFloatingProps({ "aria-label": "Sentence citations" })}
          className="evidence"
        >
          <Evidence selection={{ ...source, sentence }} close={() => setActive(null)} />
        </div>
      )}
    </div>
  );
});

function Wrapper({ heading, children }: { heading: boolean; children: ReactNode }) {
  return heading ? <h2>{children}</h2> : children;
}

function Prose({ text, names }: { text: string; names: SourceContext["names"] }) {
  const prose = text.replace(/\{@speaker:([^{}:]+)\}/g, (_, id: string) =>
    speakerName(names, id).replace(/[\p{P}\p{S}]/gu, "\\$&"),
  );
  return (
    <Markdown allowedElements={["em", "strong", "code", "del"]} unwrapDisallowed skipHtml>
      {prose}
    </Markdown>
  );
}
