import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, NavLink, Route, Routes } from "react-router";
import { AboutPage } from "./pages/AboutPage.tsx";
import { HistoryPage } from "./pages/HistoryPage.tsx";
import { HomePage } from "./pages/HomePage.tsx";
import { ReportPage } from "./pages/ReportPage.tsx";
import "./styles.css";

function App() {
  return (
    <>
      <header>
        <Link to="/" className="brand">Filings Agent</Link>
        <nav aria-label="Main">
          <NavLink to="/" end>Ask</NavLink>
          <NavLink to="/history">History</NavLink>
          <NavLink to="/how-it-works">How it works</NavLink>
        </nav>
      </header>
      <main>
        {/* a new page here also needs its path in PAGES in app/main.py */}
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/report/:id" element={<ReportPage />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/how-it-works" element={<AboutPage />} />
        </Routes>
      </main>
      <footer>Research assistance, not investment advice.</footer>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode><BrowserRouter><App /></BrowserRouter></StrictMode>,
);
