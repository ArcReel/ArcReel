import { type ReactNode } from "react";
import Head from "@docusaurus/Head";
import useDocusaurusContext from "@docusaurus/useDocusaurusContext";
import OriginalSiteMetadata from "@theme-original/SiteMetadata";
import { getSiteTagline, getSiteTitle } from "../../i18n/siteMetadata";

export default function SiteMetadata(): ReactNode {
  const { i18n } = useDocusaurusContext();
  const title = getSiteTitle();
  const tagline = getSiteTagline();
  const llmsHref = i18n.currentLocale === "en" ? "/en/llms.txt" : "/llms.txt";

  return (
    <>
      <OriginalSiteMetadata />
      <Head>
        <title>{title}</title>
        <meta property="og:title" content={title} />
        <meta name="description" content={tagline} />
        <meta property="og:description" content={tagline} />
        <link rel="alternate" type="text/plain" title="LLMs Index" href={llmsHref} />
      </Head>
    </>
  );
}
