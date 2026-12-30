import { useEffect } from "react";
import { Route, Routes, Link, useLocation } from "react-router-dom";
import { applyDesign, teevisionOn } from "./design.js";
import Register from "./pages/Register.jsx";
import Confirmation from "./pages/Confirmation.jsx";
import Gallery from "./pages/Gallery.jsx";
import Admin from "./pages/Admin.jsx";
import AdminParticipants from "./pages/AdminParticipants.jsx";
import AdminIdentify from "./pages/AdminIdentify.jsx";
import AdminReview from "./pages/AdminReview.jsx";
import AdminUpload from "./pages/AdminUpload.jsx";
import AdminLongUpload from "./pages/AdminLongUpload.jsx";
import AdminClips from "./pages/AdminClips.jsx";
import AdminClipsAi from "./pages/AdminClipsAi.jsx";
import AdminBroadcastClips from "./pages/AdminBroadcastClips.jsx";
import AdminCameras from "./pages/AdminCameras.jsx";
import AdminCamerasOld from "./pages/AdminCamerasOld.jsx";
import AdminCaptureLab from "./pages/AdminCaptureLab.jsx";
import AdminUploadVideos from "./pages/AdminUploadVideos.jsx";
import AdminProduction from "./pages/AdminProduction.jsx";
import AdminProductionFlow from "./pages/AdminProductionFlow.jsx";
import AdminFlowManual from "./pages/AdminFlowManual.jsx";
import AdminSwingAudit from "./pages/AdminSwingAudit.jsx";
import AdminProducedClips from "./pages/AdminProducedClips.jsx";
import AdminCourses from "./pages/AdminCourses.jsx";
import AdminShowcase from "./pages/AdminShowcase.jsx";
import Login from "./pages/Login.jsx";
import Signup from "./pages/Signup.jsx";
import CoursePicker from "./pages/CoursePicker.jsx";
import SampleGallery from "./pages/SampleGallery.jsx";
import Legal from "./pages/Legal.jsx";
import Invite from "./pages/Invite.jsx";
import Pay from "./pages/Pay.jsx";
import Contests from "./pages/Contests.jsx";
import PlayerProfile from "./pages/PlayerProfile.jsx";
import ForgotPassword from "./pages/ForgotPassword.jsx";
import ResetPassword from "./pages/ResetPassword.jsx";
import PlayerConsole from "./pages/PlayerConsole.jsx";
import OperatorLogin from "./pages/OperatorLogin.jsx";
import OperatorDashboard from "./pages/OperatorDashboard.jsx";
import Footer from "./components/Footer.jsx";
import VideoHost from "./components/VideoHost.jsx";
import Home from "./pages/Home.jsx";
import Watch from "./pages/Watch.jsx";
import Review from "./pages/Review.jsx";
import AdminReviews from "./pages/AdminReviews.jsx";
import Claim from "./pages/Claim.jsx";
import AdminClaims from "./pages/AdminClaims.jsx";

function ConditionalFooter() {
  const { pathname } = useLocation();
  // The redesigned home page carries its own footer inside the page.
  if (pathname === "/" && teevisionOn(pathname)) return null;
  // No footer on the in-page registration / camera flows or admin pages.
  if (pathname.startsWith("/admin")) return null;
  if (pathname.startsWith("/operator")) return null;
  if (pathname.startsWith("/r/")) return null;
  if (pathname.startsWith("/watch")) return null;
  if (pathname.startsWith("/c/")) return null;
  return (
    <div className="wrap" style={{ paddingTop: 0, paddingBottom: 32 }}>
      <Footer />
    </div>
  );
}

export default function App() {
  // Keep <html data-design> in step with the route: staff pages are
  // never restyled by the redesign.
  const { pathname } = useLocation();
  useEffect(() => { applyDesign(pathname); }, [pathname]);
  return (
    <>
      <VideoHost />
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/login" element={<Login />} />
        <Route path="/forgot-password" element={<ForgotPassword />} />
        <Route path="/reset-password" element={<ResetPassword />} />
        <Route path="/signup" element={<Signup />} />
        {/* One profile page. /me is it, resolved to whoever is
            signed in; /p/:userId is the same page shared. */}
        <Route path="/me" element={<PlayerConsole />} />
        <Route path="/me/courses/:token" element={<PlayerConsole />} />
        <Route path="/me/:section" element={<PlayerConsole />} />
        <Route path="/courses" element={<CoursePicker />} />
        <Route path="/sample" element={<SampleGallery />} />
        <Route path="/legal/:doc" element={<Legal />} />
        <Route path="/invite/:galleryToken" element={<Invite />} />
        <Route path="/pay/:participantId" element={<Pay />} />
        <Route path="/contests" element={<Contests />} />
        <Route path="/watch" element={<Watch />} />
        <Route path="/c/:shareToken" element={<Watch />} />
        <Route path="/p/:userId" element={<PlayerProfile />} />
        <Route path="/operator/login" element={<OperatorLogin />} />
        <Route path="/operator" element={<OperatorDashboard />} />
        <Route path="/r/:courseToken" element={<Register />} />
        <Route path="/confirm/:participantId" element={<Confirmation />} />
        <Route path="/g/:galleryToken" element={<Gallery />} />
        <Route path="/review/:galleryToken" element={<Review />} />
        <Route path="/claim/:galleryToken" element={<Claim />} />
        <Route path="/admin" element={<Admin />} />
        <Route path="/admin/participants" element={<AdminParticipants />} />
        <Route path="/admin/identify" element={<AdminIdentify />} />
        <Route path="/admin/upload" element={<AdminUpload />} />
        <Route path="/admin/long-upload" element={<AdminLongUpload />} />
        <Route path="/admin/clips" element={<AdminClips />} />
        <Route path="/admin/clips/ai" element={<AdminClipsAi />} />
        <Route path="/admin/broadcast-clips" element={<AdminBroadcastClips />} />
        <Route path="/admin/cameras" element={<AdminCameras />} />
        {/* The previous console, kept reachable while the table
            above catches up with it. */}
        <Route path="/admin/cameras-old"
               element={<AdminCamerasOld />} />
        <Route path="/admin/capture-lab" element={<AdminCaptureLab />} />
        <Route path="/admin/upload-videos" element={<AdminUploadVideos />} />
        <Route path="/admin/production" element={<AdminProduction />} />
        <Route path="/admin/production-flow"
               element={<AdminProductionFlow />} />
        {/* Opened from Start production flow, one recording at a time. */}
        <Route path="/admin/production-flow/manual/:uploadId"
               element={<AdminFlowManual />} />
        <Route path="/admin/swing-audit" element={<AdminSwingAudit />} />
        <Route path="/admin/produced-clips" element={<AdminProducedClips />} />
        <Route path="/admin/courses" element={<AdminCourses />} />
        <Route path="/admin/showcase" element={<AdminShowcase />} />
        <Route path="/admin/review" element={<AdminReview />} />
        <Route path="/admin/reviews" element={<AdminReviews />} />
        <Route path="/admin/claims" element={<AdminClaims />} />
        <Route
          path="*"
          element={
            <div className="wrap">
              <div className="card">
                <h1>Not found</h1>
                <Link to="/">Go home</Link>
              </div>
            </div>
          }
        />
      </Routes>
      <ConditionalFooter />
    </>
  );
}
