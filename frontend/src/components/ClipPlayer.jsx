/**
 * Video player with branded corner overlays:
 *   top-right  — course name + "Hole N, YYY Yards"
 *   bottom-right — golfer name
 *   top-left (when ball_in_cup) — ACE badge
 *
 * Overlays are CSS-composited, not burned into the media. For shareable
 * downloads we'd re-render via server-side ffmpeg (out of scope for V0).
 *
 * `overlays={false}` renders the clip bare, for grids of thumbnails.
 * The badges are sized for a player that fills the page; on a 240px
 * tile the course name alone covers the shot, and the course and hole
 * are already written above the grid anyway. THE ACE BADGE STILL
 * SHOWS: a hole in one is the one thing on a clip that is information
 * rather than decoration, and it is the whole product.
 */
export default function ClipPlayer({
  clip, courseName, golferName, yardage, overlays = true,
}) {
  // The hole's yardage only. Measured carry is gone: it was a guess
  // dressed as a number, and the hole's length is a fact.
  const yards = yardage;
  // The traced render first, as the admin produced-clips page picks
  // it. Today both columns hold the same file, so this is about
  // asking for the right thing rather than fixing a broken link.
  const src = clip.tracer_url || clip.source_url;
  return (
    <div className="clip-player">
      <video
        src={src}
        poster={clip.thumbnail_url || undefined}
        controls
        playsInline
        preload="metadata"
      />
      {clip.ball_in_cup && (
        <div className="clip-overlay clip-overlay-ace">ACE</div>
      )}
      {overlays && (
        <>
          <div className="clip-overlay clip-overlay-top-right">
            {courseName && <div className="course-name">{courseName}</div>}
            <div className="hole-info">
              Hole {clip.hole_number}
              {yards ? `, ${yards} Yards` : ""}
            </div>
          </div>
          {golferName && (
            <div className="clip-overlay clip-overlay-bottom-right">
              {golferName}
            </div>
          )}
        </>
      )}
    </div>
  );
}
