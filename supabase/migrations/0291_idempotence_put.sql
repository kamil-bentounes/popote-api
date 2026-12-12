-- ═══════════════════════════════════════════════════════════════════════════
-- 0291 · LA CLÉ D'IDEMPOTENCE COUVRE AUSSI LE `PUT` (plan Foyer et réglages, G0b, migration GM0b ; spec § 3.5)
--
-- `RouteIdempotente` exige désormais `Idempotency-Key` sur un `PUT` et garde sa réponse 24 h, comme pour un `POST` ou un
-- `PATCH`. La table de 0135 n'acceptait que ces deux méthodes : la première écriture d'un `PUT` à clé tombait en `23514`.
--
-- DROITS : aucun objet neuf ; ceux de `public.idempotency_key` (0135, 0160) ne changent pas.
-- COMPATIBLE avec l'appli en ligne : le CHECK s'élargit, toute ligne déjà écrite le respecte ; l'appli d'avant n'écrit jamais `PUT`.
-- RETOUR ARRIÈRE : `delete from public.idempotency_key where method = 'PUT'` (des réponses gardées 24 h au plus : un rejeu refera
-- l'effet ou se heurtera à `If-Match`), puis `alter table public.idempotency_key drop constraint idempotency_key_method_check, add
-- constraint idempotency_key_method_check check (method in ('POST', 'PATCH'))`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- La table ne garde que 24 h de réponses : la relire sous le verrou de l'`alter` est bref.
alter table public.idempotency_key
  drop constraint idempotency_key_method_check,
  add constraint idempotency_key_method_check check (method in ('POST', 'PATCH', 'PUT'));
