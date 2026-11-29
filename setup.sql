-- Agent de veille concurrentielle : création et remplissage de la base Supabase
-- À exécuter dans l'éditeur SQL de Supabase, sur un projet vide.
-- Le script peut être relancé sans créer de doublons.

-- 1. Les tables de configuration (écrites à la main, lues par le programme)

-- Les secteurs surveillés
create table if not exists secteurs (
  id            uuid primary key default gen_random_uuid(),
  nom           text not null unique,
  actif         boolean not null default true,
  date_creation timestamptz not null default now()
);

-- Les entreprises suivies, rattachées à un secteur
create table if not exists entreprises (
  id         uuid primary key default gen_random_uuid(),
  secteur_id uuid not null references secteurs(id) on delete cascade,
  nom        text not null,
  aliases    jsonb not null default '[]'::jsonb,   -- autres noms : produits, modèles
  site       text,
  actif      boolean not null default true,
  unique (secteur_id, nom)
);

-- Les flux RSS : rattachés à une entreprise, ou à tout le secteur (entreprise_id vide)
create table if not exists sources (
  id            uuid primary key default gen_random_uuid(),
  secteur_id    uuid not null references secteurs(id) on delete cascade,
  entreprise_id uuid references entreprises(id) on delete cascade,
  type          text not null default 'rss',
  nom           text,
  url           text not null unique,
  actif         boolean not null default true
);

-- 2. La table des résultats (écrite par l'agent à chaque run)

create table if not exists signaux (
  id                  uuid primary key default gen_random_uuid(),
  lien                text not null unique,   -- un article n'est jamais enregistré deux fois
  titre               text not null,
  entreprise          text not null,
  type_evenement      text not null,
  score_importance    integer not null check (score_importance between 1 and 5),
  resume              text,
  justification       text,
  date_publication    timestamptz,
  date_enregistrement timestamptz not null default now(),
  -- Annotations humaines, pour l'évaluation de l'agent
  type_vrai           text,
  score_vrai          integer check (score_vrai between 1 and 5)
);

-- 3. Le secteur et les entreprises suivies

insert into secteurs (nom) values ('IA/LLM')
on conflict (nom) do nothing;

insert into entreprises (secteur_id, nom, aliases, site)
select s.id, e.nom, e.aliases, e.site
from secteurs s, (values
  ('OpenAI',          '["OpenAI","ChatGPT","GPT-4o","GPT-5"]'::jsonb,   'https://openai.com'),
  ('Anthropic',       '["Anthropic","Claude"]'::jsonb,                  'https://anthropic.com'),
  ('Mistral AI',      '["Mistral","Mistral AI","Le Chat"]'::jsonb,      'https://mistral.ai'),
  ('Google DeepMind', '["DeepMind","Google DeepMind","Gemini"]'::jsonb, 'https://deepmind.google'),
  ('Meta AI',         '["Meta AI","Llama"]'::jsonb,                     'https://ai.meta.com'),
  ('Hugging Face',    '["Hugging Face","HuggingFace"]'::jsonb,          'https://huggingface.co'),
  ('Cohere',          '["Cohere"]'::jsonb,                              'https://cohere.com')
) as e(nom, aliases, site)
where s.nom = 'IA/LLM'
on conflict (secteur_id, nom) do nothing;

-- 4. Les sources

-- 4a. Flux Google News, un par entreprise.
--     Désactivés (actif = false) : Google News renvoie des erreurs 429
--     quand on l'interroge plusieurs fois de suite.
insert into sources (secteur_id, entreprise_id, nom, url, actif)
select e.secteur_id, e.id,
       'Google News – ' || e.nom,
       'https://news.google.com/rss/search?q=%22' || replace(e.nom, ' ', '%20')
         || '%22%20when%3A7d&hl=en-US&gl=US&ceid=US:en',
       false
from entreprises e
join secteurs s on s.id = e.secteur_id and s.nom = 'IA/LLM'
on conflict (url) do nothing;

-- 4b. Un seul flux Google News combiné, également désactivé pour la même raison
insert into sources (secteur_id, entreprise_id, nom, url, actif)
select s.id, null, 'Google News – IA/LLM (combiné)',
  'https://news.google.com/rss/search?q=%22OpenAI%22%20OR%20%22Anthropic%22%20OR%20%22Mistral%20AI%22%20OR%20%22Google%20DeepMind%22%20OR%20%22Meta%20AI%22%20OR%20%22Hugging%20Face%22%20OR%20%22Cohere%22%20when%3A7d&hl=en-US&gl=US&ceid=US:en',
  false
from secteurs s
where s.nom = 'IA/LLM'
on conflict (url) do nothing;

-- 4c. Presse spécialisée IA : les flux actifs, couvrant tout le secteur
insert into sources (secteur_id, entreprise_id, nom, url, actif)
select s.id, null, v.nom, v.url, true
from secteurs s, (values
  ('TechCrunch – AI',      'https://techcrunch.com/category/artificial-intelligence/feed/'),
  ('VentureBeat – AI',     'https://venturebeat.com/category/ai/feed/'),
  ('The Decoder',          'https://the-decoder.com/feed/'),
  ('Ars Technica – AI',    'https://arstechnica.com/ai/feed/'),
  ('MIT Tech Review – AI', 'https://www.technologyreview.com/topic/artificial-intelligence/feed/'),
  ('Hugging Face – Blog',  'https://huggingface.co/blog/feed.xml')
) as v(nom, url)
where s.nom = 'IA/LLM'
on conflict (url) do nothing;

-- 5. Vérification

select so.nom as source, e.nom as entreprise, so.actif, so.url
from sources so
left join entreprises e on e.id = so.entreprise_id
order by so.actif desc, e.nom nulls first;