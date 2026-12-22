-- Rows that belong to one user and point at another user's track or play.
--
-- Run as the table owner before the app moves to the mixd_app role. Expect 0 in
-- every line.
--
-- Under row-level security a merge moves only the rows its own user can see, and
-- the database refuses to delete a track that hidden rows still point at. Such a
-- track can then never be merged. Re-own it first with
-- scripts/reown_cross_tenant_tracks.py. Read-only.
--
-- On a role that the policies filter, row_security = off raises an error. Without
-- it, that role would report 0 everywhere.
SET row_security = off;

SELECT r.source, count(*) FILTER (WHERE r.user_id <> t.user_id) AS cross_tenant
FROM (
    SELECT 'track_plays' AS source, user_id, track_id FROM track_plays
    UNION ALL SELECT 'connector_plays', user_id, resolved_track_id FROM connector_plays
    UNION ALL SELECT 'track_likes', user_id, track_id FROM track_likes
    UNION ALL SELECT 'track_mappings', user_id, track_id FROM track_mappings
    UNION ALL SELECT 'track_metrics', user_id, track_id FROM track_metrics
    UNION ALL SELECT 'track_preferences', user_id, track_id FROM track_preferences
    UNION ALL SELECT 'track_preference_events', user_id, track_id FROM track_preference_events
    UNION ALL SELECT 'track_tags', user_id, track_id FROM track_tags
    UNION ALL SELECT 'track_tag_events', user_id, track_id FROM track_tag_events
    UNION ALL SELECT 'track_artists', user_id, track_id FROM track_artists
    UNION ALL SELECT 'match_reviews', user_id, track_id FROM match_reviews
    UNION ALL SELECT 'resolution_negatives', user_id, candidate_track_id FROM resolution_negatives
    UNION ALL SELECT 'playlist_assignment_members', user_id, track_id FROM playlist_assignment_members
    UNION ALL
    SELECT 'playlist_tracks', p.user_id, pt.track_id
    FROM playlist_tracks pt JOIN playlists p ON p.id = pt.playlist_id
) r
JOIN tracks t ON t.id = r.track_id
GROUP BY r.source
UNION ALL
SELECT 'play_sources', count(*)
FROM play_sources s
JOIN track_plays p ON p.id = s.track_play_id
JOIN connector_plays c ON c.id = s.connector_play_id
WHERE s.user_id <> p.user_id OR s.user_id <> c.user_id
ORDER BY source;
