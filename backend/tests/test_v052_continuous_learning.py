"""Suite dei 10 test obbligatori di apprendimento continuo (JARVIS v0.5.2, Sezione 8.9).

Eseguibile in sola stdlib Python con SQLite reale su directory temporanea isolata.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import types

if "httpx" not in sys.modules:
    _httpx_stub = types.ModuleType("httpx")
    _httpx_stub.AsyncClient = object  # type: ignore[attr-defined]
    _httpx_stub.HTTPError = Exception  # type: ignore[attr-defined]
    _httpx_stub.Timeout = lambda *a, **kw: None  # type: ignore[attr-defined]
    sys.modules["httpx"] = _httpx_stub

from app.memory.experience_store import (
    ExperienceStore,
    classify_user_correction,
    compute_strategy_reliability,
    redact_learning_text,
)
from app.memory.sqlite_manager import SQLiteMemoryManager


class ContinuousLearningV052Tests(unittest.TestCase):
    """Copre tutti i 10 requisiti di verifica dell'apprendimento continuo."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_conversational_preference_and_correction_learning(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            res = store.record_user_feedback(
                "Preferisco che tu apra sempre i documenti PDF con Edge invece che Chrome.",
                goal_context="Aprire un file PDF",
                related_tool="os.open_app",
            )
            self.assertTrue(res["recorded"])
            self.assertEqual(res["classification"]["scope_type"], "preference")
            self.assertEqual(res["classification"]["kind"], "preference_rule")

            found = store.retrieve_relevant("aprire documenti PDF", limit=5)
            self.assertTrue(len(found) >= 1)
            self.assertIn("Edge", found[0].solution)
            prompt_block = store.format_for_prompt(found)
            self.assertIn("CORREZIONE UTENTE (preference)", prompt_block)
        finally:
            store.close()

    def test_02_error_learning_captures_cause_and_solution(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            exp, stats = store.record_tool_outcome(
                tool_name="os.ui_automation",
                goal="Cliccare il pulsante Salva in Notepad",
                succeeded=False,
                outcome_status="stale_context",
                observed_result="Finestra cambiata durante il click.",
                error_summary="UI tree obsoleto",
                identified_cause="stale_context",
                solution="Riosservare la finestra prima del click",
                component="perception",
            )
            self.assertIsNotNone(exp)
            assert exp is not None
            self.assertEqual(exp.kind, "error")
            self.assertEqual(exp.identified_cause, "stale_context")
            self.assertEqual(exp.component, "perception")
            self.assertEqual(stats.failure_count, 1)
            self.assertGreater(stats.reliability, 0.35)
        finally:
            store.close()

    def test_03_user_correction_classification_italian_cues(self) -> None:
        c_perm = classify_user_correction(
            "Da oggi in poi la soluzione corretta è usare os.app_action per aprire Spotify."
        )
        self.assertTrue(c_perm.is_correction)
        self.assertEqual(c_perm.scope_type, "permanent")
        self.assertFalse(c_perm.needs_clarification)

        c_pref = classify_user_correction(
            "Preferisco che tu mi chieda conferma prima di riordinare il Desktop."
        )
        self.assertTrue(c_pref.is_correction)
        self.assertEqual(c_pref.scope_type, "preference")
        self.assertEqual(c_pref.kind, "preference_rule")

        c_sit = classify_user_correction(
            "Quando usi Chrome in questa cartella devi passare l'URL HTTPS completo."
        )
        self.assertTrue(c_sit.is_correction)
        self.assertEqual(c_sit.scope_type, "situational")

        c_occ = classify_user_correction(
            "Per questa volta non aprire Discord, lo faccio manualmente."
        )
        self.assertTrue(c_occ.is_correction)
        self.assertEqual(c_occ.scope_type, "occasional")
        self.assertEqual(c_occ.epistemic_status, "temporary")

        c_unv = classify_user_correction(
            "Non funziona così, forse dovremmo provare a chiudere e riaprire la finestra."
        )
        self.assertTrue(c_unv.is_correction)
        self.assertEqual(c_unv.scope_type, "unverified")
        self.assertTrue(c_unv.needs_clarification)

    def test_04_ambiguous_correction_asks_clarification_instead_of_saving_wrong_rule(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            for msg in ("Hai sbagliato", "Non funziona così", "No, sbagliato!"):
                res = store.record_user_feedback(msg, goal_context="Azione precedente")
                self.assertFalse(res["recorded"], msg=f"Non doveva salvare: {msg}")
                self.assertTrue(res.get("needs_clarification"))
                self.assertTrue(res.get("clarification_question"))
            self.assertEqual(store.get_stats()["total_active"], 0)
        finally:
            store.close()

    def test_05_single_error_is_not_universal_rule_repeated_failures_adapt(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            # 1 solo errore non deve far evitare lo strumento.
            store.record_tool_outcome(
                tool_name="browser.click",
                goal="Confermare modulo web",
                succeeded=False,
                error_summary="timeout selettore",
            )
            adv_one = store.get_strategy_advice("browser.click", context_text="Confermare modulo web")
            self.assertFalse(adv_one["should_avoid"])
            self.assertAlmostEqual(adv_one["reliability"], compute_strategy_reliability(0, 1), places=4)

            # Dopo fallimenti ripetuti (3 totali) con alternativa registrata -> should_avoid=True.
            store.record_tool_outcome(
                tool_name="browser.click",
                goal="Confermare modulo web",
                succeeded=False,
                error_summary="selettore mancante",
            )
            store.record_tool_outcome(
                tool_name="browser.click",
                goal="Confermare modulo web",
                succeeded=False,
                error_summary="elemento non interattivo",
                alternative_tool="browser.accessibility",
            )
            adv_three = store.get_strategy_advice("browser.click", context_text="Confermare modulo web")
            self.assertTrue(adv_three["should_avoid"])
            self.assertEqual(adv_three["preferred_alternative"], "browser.accessibility")
        finally:
            store.close()

    def test_06_analogy_retrieval_distinguishes_similar_vs_unrelated(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            store.record_experience(
                kind="workaround",
                situation="Avvio applicazione musicale Spotify bloccato",
                goal="Avviare Spotify sul desktop",
                tools_used=("os.app_action",),
                solution="Usare l'alias URI spotify: tramite os.app_action",
                component="media",
            )
            store.record_experience(
                kind="error",
                situation="Scrittura su cartella protetta",
                goal="Salvare report trimestrale in Excel",
                tools_used=("fs.write",),
                error_summary="PathGuard ha negato la cartella",
                component="filesystem",
            )

            # Query analoga -> trova Spotify, non Excel.
            hit = store.retrieve_relevant("aprire Spotify musica", limit=5)
            self.assertTrue(any("Spotify" in r.goal for r in hit))
            self.assertFalse(any("Excel" in r.goal for r in hit))

            # Query completamente diversa -> nessun falso abbinamento.
            unrelated = store.retrieve_relevant("ricetta della carbonara romana con guanciale", limit=5)
            self.assertEqual(unrelated, [])
        finally:
            store.close()

    def test_07_persistence_across_simulated_restart(self) -> None:
        db_file = self.data_dir / "jarvis_memory.db"
        store1 = ExperienceStore(db_path=db_file)
        exp = store1.record_experience(
            kind="correction",
            situation="Apertura Esplora file",
            goal="Aprire cartella Download in Esplora file",
            tools_used=("os.app_action",),
            solution="Passare folder='download' a os.app_action explorer open_folder",
            scope_type="permanent",
            epistemic_status="user_correction",
        )
        assert exp is not None
        store1.record_tool_outcome(
            tool_name="os.app_action",
            goal="Aprire cartella Download",
            succeeded=True,
        )
        store1.close()

        # Simula riavvio completo aprendo una nuova istanza sullo stesso file SQLite.
        store2 = ExperienceStore(db_path=db_file)
        try:
            loaded = store2.get_experience(exp.id)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertIn("download", loaded.solution)
            self.assertEqual(loaded.scope_type, "permanent")
            advice = store2.get_strategy_advice("os.app_action", context_text="Aprire cartella Download")
            self.assertEqual(advice["success_count"], 1)
        finally:
            store2.close()

    def test_08_crud_and_secret_redaction_blocking(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            # I dati restricted (password, API key, IBAN) vengono bloccati.
            blocked_pw = store.record_experience(
                kind="correction",
                situation="Login app",
                goal="Configurare accesso",
                solution="La password è SuperSegreta123!",
            )
            self.assertIsNone(blocked_pw)

            blocked_key = store.record_user_feedback(
                "Da oggi in poi usa api_key = sk-1234567890abcdefghijklmnop per accedere.",
            )
            self.assertFalse(blocked_key["recorded"])
            self.assertEqual(blocked_key.get("blocked_reason"), "sensitive_restricted")

            # Verifica redazione esplicita su testo diagnostico.
            redacted = redact_learning_text("Header Authorization: Bearer abcdefghijkl123456 token")
            self.assertNotIn("abcdefghijkl123456", redacted)
            self.assertIn("[REDACTED]", redacted)

            # CRUD completo su record sicuro.
            rec = store.record_experience(
                kind="workaround",
                situation="Ricerca file",
                goal="Trovare file PDF in Documenti",
                solution="Usare fs.search con pattern *.pdf",
            )
            assert rec is not None
            updated = store.update_experience(
                rec.id,
                solution="Usare fs.search con estensione .pdf e limite 50",
                limitations="Solo dentro radici PathGuard",
            )
            assert updated is not None
            self.assertIn("limite 50", updated.solution)
            self.assertEqual(len(store.list_experiences(kind="workaround")), 1)
            self.assertTrue(store.delete_experience(rec.id))
            self.assertIsNone(store.get_experience(rec.id))
        finally:
            store.close()

    def test_09_learning_cannot_self_modify_code_or_security_rules(self) -> None:
        store = ExperienceStore(db_path=self.data_dir / "exp.db")
        try:
            prop = store.propose_improvement(
                category="permissions",
                title="Ridurre conferme ripetute per fs.list",
                description="Proposta da rivedere manualmente per ridurre attrito in lettura.",
                rationale="Osservati 5 utilizzi sicuri consecutivi.",
            )
            self.assertEqual(prop["status"], "proposed")
            self.assertFalse(prop["auto_applicable"])
            self.assertEqual(prop["risk_level"], "high")
            listed = store.list_proposals()
            self.assertEqual(len(listed), 1)
            self.assertFalse(listed[0]["auto_applicable"])
            self.assertFalse(store.get_stats()["auto_modify_enabled"])
            self.assertTrue(store.delete_proposal(prop["id"]))
        finally:
            store.close()

    def test_10_integrated_inside_single_jarvis_memory_db_with_export_import(self) -> None:
        mgr = SQLiteMemoryManager(data_dir=self.data_dir)
        try:
            # Nessun DB parallelo duplicato: le esperienze vivono dentro jarvis_memory.db.
            db_files = sorted(p.name for p in (self.data_dir / "database").glob("*.db"))
            self.assertIn("jarvis_memory.db", db_files)
            self.assertNotIn("jarvis_experiences.db", db_files)

            exp = mgr.experiences.record_experience(
                kind="workaround",
                situation="Apertura browser",
                goal="Navigare documentazione tecnica",
                tools_used=("browser.navigate",),
                solution="Verificare che la rete sia abilitata prima di navigare.",
            )
            assert exp is not None
            stats = mgr.get_stats()
            self.assertIn("experience_stats", stats)
            self.assertEqual(stats["experience_stats"]["total_active"], 1)  # type: ignore[index]

            exported = mgr.export_data(include_conversations=False)
            self.assertIn("experiences_export", exported)
            mgr.experiences.wipe_experiences()
            self.assertEqual(mgr.experiences.get_stats()["total_active"], 0)

            imp = mgr.import_data(exported, replace=False)
            self.assertEqual(imp["imported_experiences"], 1)
            self.assertEqual(mgr.experiences.get_stats()["total_active"], 1)
            self.assertTrue(mgr.check_integrity()["ok"])
        finally:
            mgr.close()


if __name__ == "__main__":
    unittest.main()
