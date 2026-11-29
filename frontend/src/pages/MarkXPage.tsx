import { Page, PageHeader, Tabs, TabsContent, TabsList, TabsTrigger, TextLink } from '../components/ui';
import MarkXBack from '../components/markx/MarkXBack';
import MarkXRoundup from '../components/markx/MarkXRoundup';
import { MarkXBriefing, MarkXWorker } from '../components/markx/MarkXOverview';
import MarkXEntities from '../components/markx/MarkXEntities';
import { useSearchParams } from 'react-router-dom';

const TABS = ['news', 'briefing', 'entities', 'worker'] as const;
type Tab = (typeof TABS)[number];

/**
 * Mark X, `/markx`, while INSIGHT_MARKX is on: back in the news and the roundups, the day's briefing, the entities,
 * and the worker's queue and runs. Its News is the reader's News now (0286: one News, with "How Mark X built it").
 */
export default function MarkXPage() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = (TABS as readonly string[]).includes(params.get('tab') ?? '') ? (params.get('tab') as Tab) : 'news';
  return (
    <Page>
      <PageHeader
        title="Mark X"
        meta="Haiku reads and judges every post; its stories are your News"
      >
        <Tabs value={tab} onValueChange={(next) => setParams(next === 'news' ? {} : { tab: next }, { replace: true })}>
          <TabsList aria-label="Mark X">
            {TABS.map((t) => <TabsTrigger key={t} value={t}>{t}</TabsTrigger>)}
          </TabsList>
          <TabsContent value="news">
            <p className="pb-3 text-[0.875rem] text-fg-2">
              Mark X&apos;s News is your <TextLink to="/?view=news">News</TextLink> now: its rows, sections, chains and
              what came true are there, and &ldquo;How Mark X built it&rdquo; shows every row against Mark IX.
            </p>
            <MarkXBack /><MarkXRoundup />
          </TabsContent>
          <TabsContent value="briefing"><MarkXBriefing /></TabsContent>
          <TabsContent value="entities"><MarkXEntities /></TabsContent>
          <TabsContent value="worker"><MarkXWorker /></TabsContent>
        </Tabs>
      </PageHeader>
    </Page>
  );
}
