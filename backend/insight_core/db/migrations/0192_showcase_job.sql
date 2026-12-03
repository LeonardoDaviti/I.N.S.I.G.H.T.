-- 0192_showcase_job.sql (Stealth v10.65, 0284: the Showcase export)
--
-- The Showcase's hourly export (markx/jobs.py Jobs.showcase, showcase/export.py) has its mx_jobs row: 0185's list +
-- 'showcase'. No row is rewritten.
ALTER TABLE mx_jobs DROP CONSTRAINT IF EXISTS mx_jobs_job_check;
ALTER TABLE mx_jobs ADD CONSTRAINT mx_jobs_job_check CHECK (job IN ('candidates', 'decide', 'plan', 'news', 'tracks',
                                                                    'unread', 'main_source', 'discover', 'official',
                                                                    'stories', 'entities', 'discussions', 'lane',
                                                                    'showcase'));
