import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api.js";
import { readAdminPassword } from "../adminAuth.js";
import { Brand } from "../components/Brand.jsx";
import CutRoom from "../components/CutRoom.jsx";
import { VideoLightbox } from "../components/VideoLightbox.jsx";

/*
 * CUTTING ONE RECORDING, AS A PAGE.
 *
 * THE SCREEN ITSELF IS `CutRoom`, which the Production Flow page
 * opens as a dialog from the raw card. This is the same component
 * with a URL in front of it: a deep link somebody can bookmark, send
 * to the other operator, or come back to after a reload.
 *
 * ONE IMPLEMENTATION, because the alternative is two that agree until
 * they do not. Everything that makes this screen worth using -- the
 * listener starting itself, each cut listed with the frame it heard,
 * marking the ones it missed, deleting the ones it imagined -- is in
 * the component, and a change to any of it reaches both.
 */
export default function AdminFlowManual() {
  const { uploadId } = useParams();
  const adminPassword = readAdminPassword();
  const [row, setRow] = useState(null);
  const [viewer, setViewer] = useState(null);

  useEffect(() => {
    let dead = false;
    api.flowRawOne(adminPassword, uploadId)
      .then((r) => { if (!dead) setRow(r); })
      .catch(() => { /* the room says so itself */ });
    return () => { dead = true; };
  }, [adminPassword, uploadId]);

  return (
    <div className="wrap wide">
      <Brand subtitle="Operator Console" />
      <div className="nav">
        <Link to="/admin">Dashboard</Link>
        <Link to="/admin/production-flow">Production Flow</Link>
        <span className="active">Cutting</span>
      </div>

      <div className="card tight">
        <div className="small">
          <b>Cutting #{uploadId}</b>{" "}
          <span className="muted tiny">
            {row?.hole_number ? `Hole ${row.hole_number} · ` : ""}
            {row?.course_name || ""}
          </span>
        </div>
      </div>

      <CutRoom
        uploadId={Number(uploadId)}
        adminPassword={adminPassword}
        onOpenVideo={(url, title) => setViewer({ url, title })}
      />

      <VideoLightbox
        url={viewer?.url}
        title={viewer?.title}
        onClose={() => setViewer(null)}
      />
    </div>
  );
}
