-- 0194_search_hyphen_names.sql (Stealth v10.68, issue 0307 fix 5: a hyphenated model name finds what its spaced form finds)
--
-- "Qwen4-35B-A3B" found 1 post where "Qwen 4 35B A3B" found 30+ (break test 2026-12-06, G16). websearch_to_tsquery
-- reads a hyphenated word as one phrase, the compound and its pieces in a row ('qwen4-35b-a3b' <-> 'qwen4' <-> '35b'
-- <-> 'a3b'), and search_version_words keeps a phrase's words as written (0042: an OR inside a phrase loses matches).
-- So only a text written exactly that way matched; "Qwen 4 35B-A3B", "Qwen4 35B A3B" never did. A dotted version word
-- ("Qwen3.8-27B") is one lexeme and already reads as (W | its parts).
--
-- Now a hyphenated NAME of the query (letters and digits side by side in it, no dot, not quoted, not excluded with a
-- leading "-", not next to `or`) is read as (the query as written | the query with that name's hyphens as spaces):
-- each piece then reads as a word of its own, version words by their parts (search_version_words), as the spaced query
-- does. A hyphenated word without a digit ("state-of-the-art", "e-mail") is no name and reads as before. Only the
-- query's reading changes: no vector is rewritten, nothing is refilled.
--
-- search_query, search_query_words and search_query_english keep their names (repo_search.py names them); their
-- 0095 bodies become search_query_plain, search_query_words_plain and search_query_english_plain. Idempotent.

CREATE OR REPLACE FUNCTION search_query_plain(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
BEGIN
  RETURN search_version_words(search_pair_versions(websearch_to_tsquery('russian', normalize(q, NFKC))));
END
$$;

CREATE OR REPLACE FUNCTION search_query_words_plain(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
BEGIN
  RETURN search_version_words(websearch_to_tsquery('russian', normalize(q, NFKC)));
END
$$;

CREATE OR REPLACE FUNCTION search_query_english_plain(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
BEGIN
  RETURN search_pair_versions(websearch_to_tsquery('english', q));
END
$$;

-- The query with its hyphenated names' hyphens as spaces; NULL when it has none (or the query quotes a phrase, or
-- uses `or`: the alternative is not read there).
CREATE OR REPLACE FUNCTION search_hyphen_spaced(q text) RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
  t text := normalize(q, NFKC);
  out text := '';
  word text;
  found boolean := FALSE;
BEGIN
  IF t IS NULL OR length(t) > 500 OR t ~ '"' OR t ~* '(^|\s)or(\s|$)' THEN
    RETURN NULL;
  END IF;
  FOREACH word IN ARRAY regexp_split_to_array(btrim(t), '\s+') LOOP
    IF word ~ '^[[:alnum:]]+(-[[:alnum:]]+)+$' AND word !~ '\.'
       AND word ~ '[[:alpha:]][0-9]|[0-9][[:alpha:]]' THEN
      word := replace(word, '-', ' ');
      found := TRUE;
    END IF;
    out := out || ' ' || word;
  END LOOP;
  RETURN CASE WHEN found THEN btrim(out) END;
END
$$;

-- A search's words (0095's), a hyphenated name also read with its hyphens as spaces.
CREATE OR REPLACE FUNCTION search_query(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
  spaced text := search_hyphen_spaced(q);
BEGIN
  IF spaced IS NULL THEN
    RETURN search_query_plain(q);
  END IF;
  RETURN search_query_plain(q) || search_query_plain(spaced);
END
$$;

CREATE OR REPLACE FUNCTION search_query_words(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
  spaced text := search_hyphen_spaced(q);
BEGIN
  IF spaced IS NULL THEN
    RETURN search_query_words_plain(q);
  END IF;
  RETURN search_query_words_plain(q) || search_query_words_plain(spaced);
END
$$;

CREATE OR REPLACE FUNCTION search_query_english(q text) RETURNS tsquery
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
  spaced text := search_hyphen_spaced(q);
BEGIN
  IF spaced IS NULL THEN
    RETURN search_query_english_plain(q);
  END IF;
  RETURN search_query_english_plain(q) || search_query_english_plain(spaced);
END
$$;
