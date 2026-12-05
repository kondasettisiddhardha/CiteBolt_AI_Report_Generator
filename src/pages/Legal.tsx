import { Link } from "react-router-dom";
import { usePublicConfig } from "@/lib/config";

const ENV_SUPPORT_EMAIL = (import.meta.env.VITE_SUPPORT_EMAIL as string | undefined)?.trim() || "";

function LegalLayout({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="text-left">
      <div className="max-w-[760px]">
        <p className="text-[13px] font-semibold uppercase tracking-[0.2em] text-accent">Legal</p>
        <h1 className="mt-2 text-[28px] font-bold tracking-tight text-fg sm:text-[34px]">{title}</h1>
        <div className="mt-6 space-y-5 text-[15px] leading-relaxed text-muted [&_h2]:mt-6 [&_h2]:text-base [&_h2]:font-semibold [&_h2]:text-fg">
          {children}
        </div>
      </div>
    </div>
  );
}

export function Privacy() {
  const { support_email: configEmail, run_retention_days: retentionDays } = usePublicConfig();
  const contactEmail = configEmail || ENV_SUPPORT_EMAIL;

  return (
    <LegalLayout title="Privacy Policy">
      <p>
        CiteBolt stores only the data needed to authenticate your account, run research reports,
        and let you export or delete your work. This page explains accurately what is stored and
        what leaves the server.
      </p>

      <h2>What we store</h2>
      <ul className="list-disc space-y-1.5 pl-5">
        <li>
          <strong>Account & sign-in codes:</strong> Your email address, account creation timestamp,
          and temporary one-time codes stored only as salted PBKDF2-HMAC-SHA256 hashes (single-use,
          10-minute expiry; expired codes are purged automatically).
        </li>
        <li>
          <strong>Runs & reports:</strong> Your research topics, any background or source text you
          paste or upload, custom outlines or front-matter fields you submit, generated Markdown
          reports, cited source metadata, and run statistics (status, timestamps, word/token counts,
          and estimated cost). Uploaded PDF/DOCX reference files used for heading extraction are
          parsed only for headings and immediately removed without saving file contents on disk.
        </li>
        <li>
          <strong>Settings & saved templates:</strong> Saved outline templates and preferences
          (theme, default report type, default export format, and optional completion email toggle).
        </li>
        <li>
          <strong>Contact messages:</strong> Your name, email address, subject, and message when you
          submit the contact form.
        </li>
      </ul>

      <h2>No tracking or advertising</h2>
      <p>
        CiteBolt sets only an essential httpOnly session cookie (<code>citebolt_session</code>) used
        for authentication, plus optional browser localStorage preferences (theme, draft composer
        state, and browser-notification toggle). We do not use third-party analytics scripts, ad
        trackers, or external font tracking CDNs.
      </p>

      <h2>Third-party processors</h2>
      <ul className="list-disc space-y-1.5 pl-5">
        <li>
          <strong>LLM inference (Groq API):</strong> Topics, supplied background/source text,
          outlines, and section drafts are sent to the configured language model provider to generate
          reports. Your email address and account ID are never sent to the LLM.
        </li>
        <li>
          <strong>Web search (Tavily API / DuckDuckGo):</strong> Search queries derived from your
          topic/chapter headings are sent to retrieve public web sources. Your email address and
          uploaded source material are never sent to search providers.
        </li>
        <li>
          <strong>Transactional email (Brevo, Resend, or SMTP):</strong> Used to deliver 6-digit
          sign-in codes, optional report-ready emails (off by default), and contact form messages.
        </li>
        <li>
          <strong>Infrastructure hosting & database:</strong> Application containers and persistent
          database storage (PostgreSQL or local SQLite) run on the configured hosting environment.
        </li>
      </ul>

      <h2>Retention, export & deletion</h2>
      <ul className="list-disc space-y-1.5 pl-5">
        <li>
          {retentionDays > 0
            ? `Saved runs older than ${retentionDays} days are automatically deleted according to this server's retention setting.`
            : "Saved runs remain in your account until you delete them (unless automated retention is enabled by the server administrator)."}
        </li>
        <li>
          <strong>Download your data:</strong> Use{" "}
          <Link to="/settings" className="text-accent underline underline-offset-2">
            Settings → Download my data
          </Link>{" "}
          to export a JSON archive of your account, settings, runs, templates, and contact messages.
        </li>
        <li>
          <strong>Delete your data:</strong> Delete individual runs anytime, remove all runs via{" "}
          <strong>Settings → Delete all my runs</strong>, or permanently erase your entire account,
          runs, templates, settings, OTP codes, and contact messages using{" "}
          <strong>Settings → Delete my account and all my data</strong>.
        </li>
      </ul>

      <h2>Contact</h2>
      <p>
        For privacy or data requests, reach us via the{" "}
        <Link to="/contact" className="text-accent underline underline-offset-2">
          contact page
        </Link>
        {contactEmail ? (
          <>
            {" "}
            or email{" "}
            <a
              href={`mailto:${contactEmail}`}
              className="text-accent underline underline-offset-2"
            >
              {contactEmail}
            </a>
          </>
        ) : null}
        .
      </p>
    </LegalLayout>
  );
}

export function Terms() {
  const { support_email: configEmail } = usePublicConfig();
  const contactEmail = configEmail || ENV_SUPPORT_EMAIL;

  return (
    <LegalLayout title="Terms of Service">
      <p>
        CiteBolt generates draft research reports using automated language models and public web
        sources. Use generated output as a drafting aid and never rely on it unverified.
      </p>

      <h2>AI-generated content & verification notice</h2>
      <p>
        AI-generated reports can contain factual errors, omissions, misread numbers, or incomplete
        citations. You must independently review and verify all claims, figures, and cited sources
        before relying on a report or submitting it for academic, professional, or public use.
      </p>

      <h2>Acceptable use</h2>
      <ul className="list-disc space-y-1.5 pl-5">
        <li>Do not use CiteBolt for unlawful activity or to infringe third-party rights.</li>
        <li>Do not attempt to bypass rate limits, scrape, overload, or probe the service.</li>
        <li>Accounts are subject to per-day and active-run quotas to ensure fair availability.</li>
      </ul>

      <h2>Your content</h2>
      <p>
        You retain ownership of the topics, source material, and generated reports in your account,
        and you are responsible for ensuring you have permission to upload any material you submit.
        You may export or permanently delete your data at any time from Settings.
      </p>

      <h2>Contact & updates</h2>
      <p>
        Questions about these terms can be sent through the{" "}
        <Link to="/contact" className="text-accent underline underline-offset-2">
          contact page
        </Link>
        {contactEmail ? ` (${contactEmail})` : ""}. Continued use after updates constitutes
        acceptance of the revised terms.
      </p>
    </LegalLayout>
  );
}
