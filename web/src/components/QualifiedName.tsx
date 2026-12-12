import { Fragment } from "react";

// a dotted name like django.contrib.auth.views.RedirectURLMixin. on a narrow
// screen it wraps after a dot, not in the middle of a word
export function QualifiedName({ name }: { name: string }) {
  const parts = name.split(".");
  return (
    <code>
      {parts.map((part, i) => (
        <Fragment key={i}>
          {i > 0 && "."}
          {i > 0 && <wbr />}
          {part}
        </Fragment>
      ))}
    </code>
  );
}
