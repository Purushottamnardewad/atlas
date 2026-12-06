import type { Place } from "../api";
import { where } from "../format";

interface Props {
  place: Place;
  onOpen: (place: Place) => void;
  className?: string;
}

// a file:line reference that opens the lines in the source panel
export function PlaceLink({ place, onOpen, className = "place" }: Props) {
  return (
    <button type="button" className={className} onClick={() => onOpen(place)} title="Show these lines">
      {where(place)}
    </button>
  );
}
