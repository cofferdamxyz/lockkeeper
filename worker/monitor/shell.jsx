import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { LayerCard } from "@cloudflare/kumo/components/layer-card";
import { Badge } from "@cloudflare/kumo/components/badge";
import style from "./monitor.css?inline";

const sections = [
  ["queue", "Landing queue", "Clef suggests an order. A person decides what lands."],
  ["flight", "In flight", "Branches, file overlaps and live claims across the selected repositories."],
  ["landed", "Landed recently", "Changes to default branches in the last @@hours@@ hours."],
  ["decisions", "Clef's decisions", "Recommendations and outcomes, newest first."],
  ["repositories", "Repositories", "All repositories visible to Lockkeeper."],
];

function Panel({ item: [slot, title, summary], index }) {
  return <section>
    <LayerCard className="panel">
      <LayerCard.Secondary className="panel-head">
        <Badge variant="secondary" className="ordinal">{String(index+1).padStart(2, "0")}</Badge>
        <div><h2>{title}</h2><p>{summary}</p></div>
      </LayerCard.Secondary>
      <LayerCard.Primary className="panel-body">{'@@'+slot+'@@'}</LayerCard.Primary>
    </LayerCard>
  </section>;
}

function Monitor() {
  return <main>
    <header className="mast">
      <div className="brand">@@mark@@<h1>Lockkeeper</h1><Badge variant="secondary" className="mode">Read only</Badge></div>
      @@navigation@@
      <p>Polled @@poll@@ · Advised @@advice@@</p>
    </header>
    <div className="intro"><div className="eyebrow">Engineering / Activity</div>
      <div className="headline">Repository overview</div>
      <ul className="stats">@@stats@@</ul>
    </div>
    @@notes@@
    <nav aria-label="Repository">@@filters@@</nav>
    <div className="attention">@@attention@@</div>
    {sections.map((item,index) => <Panel key={item[0]} item={item} index={index}/>)}
    <footer>Signed in as @@identity@@. Refreshes every minute. Check current claims before editing.</footer>
  </main>;
}

export const shell = renderToStaticMarkup(<Monitor/>);
export const css = style;
