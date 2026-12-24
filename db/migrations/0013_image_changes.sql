-- ---------------------------------------------------------------------------
-- 0013: where in the user's own photo each point of a review belongs.
--
-- Written after the review when IMAGE_MODE is "marks" (graph/marks.py): the size of the
-- photo, and for every point its number, what to do, and the places in percent of the
-- photo. Null for every analysis whose picture is an AI edit (IMAGE_MODE "reset").
-- Additive only, and the API also runs without this column as long as the mode is "reset".
-- ---------------------------------------------------------------------------
alter table public.analyses
    add column if not exists image_changes jsonb;
