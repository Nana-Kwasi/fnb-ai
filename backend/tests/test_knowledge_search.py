"""Knowledge retrieval must be about the question that was asked.

The previous implementation took the four most recently uploaded chunks and ignored the
message entirely — the argument was accepted and never read. Whatever had been uploaded last
was appended to replies as though it answered the question.
"""
import unittest

from app.services.knowledge_search import EMBEDDING_DIM, embed_text, rank_by_similarity


class _Chunk:
    def __init__(self, content, embedding=None):
        self.content = content
        self.category = "policy"
        self.embedding = embedding if embedding is not None else embed_text(content)


def _embedder_available() -> bool:
    from app.services.knowledge_search import get_embedder

    return get_embedder() is not None


@unittest.skipUnless(_embedder_available(), "sentence-transformers not available")
class TestSimilarityRetrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = _Chunk("To reset your PIN, visit any ATM and select Change PIN.")
        cls.hours = _Chunk("Branch opening hours are Monday to Friday, 8am to 5pm.")
        cls.card = _Chunk("If your card is lost or stolen, call the hotline to block it.")
        cls.docs = [cls.pin, cls.hours, cls.card]

    def test_the_relevant_chunk_ranks_first(self):
        for query, expected in (
            ("how do I change my pin", self.pin),
            ("what time does the branch close", self.hours),
            ("my card was stolen", self.card),
        ):
            with self.subTest(query=query):
                hits = rank_by_similarity(query, self.docs, top_k=3)
                self.assertTrue(hits, "expected at least one match")
                self.assertIs(hits[0], expected)

    def test_an_unrelated_question_retrieves_nothing(self):
        """Attaching an irrelevant policy paragraph is worse than attaching none."""
        self.assertEqual(rank_by_similarity("what is the capital of france", self.docs), [])

    def test_empty_knowledge_base_is_not_an_error(self):
        self.assertEqual(rank_by_similarity("anything", []), [])

    def test_top_k_is_respected(self):
        self.assertLessEqual(len(rank_by_similarity("card pin branch", self.docs, top_k=1)), 1)

    def test_chunks_without_a_usable_embedding_are_skipped(self):
        """A vector of the wrong length cannot be scored, and one from a different encoder
        would score confidently and wrongly. Both are excluded rather than guessed at."""
        broken = [
            _Chunk("no embedding at all", embedding=None if False else []),
            _Chunk("wrong dimensions", embedding=[0.1] * 7),
        ]
        self.assertEqual(rank_by_similarity("anything at all", broken), [])

    def test_embeddings_are_the_expected_width(self):
        vec = embed_text("hello")
        self.assertIsNotNone(vec)
        self.assertEqual(len(vec), EMBEDDING_DIM)

    def test_embeddings_are_normalised(self):
        """rank_by_similarity uses a plain dot product, which is only the cosine when the
        vectors are unit length."""
        vec = embed_text("a sentence about banking")
        norm = sum(x * x for x in vec) ** 0.5
        self.assertAlmostEqual(norm, 1.0, places=3)

    def test_blank_query_embeds_to_nothing(self):
        self.assertIsNone(embed_text("   "))


class TestChunking(unittest.TestCase):
    """A chunk is the unit of retrieval, so it should be about one thing. Packing several
    topics into one chunk averages their embedding and matches none of them well — that is
    how 'are you open on Saturday' retrieved a paragraph about stolen cards."""

    def setUp(self):
        from app.services.knowledge_search import CHUNK_MAX_CHARS, chunk_text

        self.chunk_text = chunk_text
        self.max = CHUNK_MAX_CHARS

    def test_each_topic_becomes_its_own_chunk(self):
        doc = (
            "Lost cards. Call the hotline immediately and we will block the card.\n\n"
            "Overdraft charges. An unarranged overdraft costs 25 cedis plus interest.\n\n"
            "Branch hours. All branches open Monday to Friday from 8am to 5pm."
        )
        chunks = self.chunk_text(doc)
        self.assertEqual(len(chunks), 3)
        self.assertTrue(chunks[0].startswith("Lost cards"))
        self.assertTrue(chunks[2].startswith("Branch hours"))

    def test_no_chunk_ever_exceeds_the_bound(self):
        """Includes the case that caught me: a short carried fragment joined to a full-size
        paragraph produced a chunk longer than the splitter would ever create."""
        cases = [
            "Heading\n\nShort note.\n\n" + ("A long paragraph. " * 60) + "\n\nAnother topic.",
            "X" * 5000,
            "word " * 400,
            "\n\n".join(f"Note {i}." for i in range(30)),
            "First para.\r\n\r\nSecond para about fees.",
        ]
        for doc in cases:
            with self.subTest(doc=doc[:30]):
                for chunk in self.chunk_text(doc):
                    self.assertLessEqual(len(chunk), self.max)

    def test_long_paragraphs_are_split_not_truncated(self):
        """Silently dropping the back half of a policy clause is the worse failure."""
        body = "A long paragraph. " * 60
        joined = " ".join(self.chunk_text(body)).replace("\n\n", " ")
        self.assertIn("A long paragraph.", joined)
        self.assertGreaterEqual(len(joined), len(body.strip()) - 20)

    def test_words_are_never_split_mid_token(self):
        for chunk in self.chunk_text("supercalifragilistic " * 80):
            self.assertFalse(chunk.startswith("alifrag"), "split inside a word")

    def test_empty_and_trivial_documents(self):
        self.assertEqual(self.chunk_text(""), [])
        self.assertEqual(self.chunk_text("   "), [])
        self.assertEqual(self.chunk_text("hello"), ["hello"])

    def test_no_chunk_is_blank(self):
        for chunk in self.chunk_text("A.\n\n\n\nB.\n\n   \n\nC."):
            self.assertTrue(chunk.strip())


class TestEmbeddingColumnRoundTrip(unittest.TestCase):
    def test_embedding_type_binds_a_list_not_a_json_string(self):
        """The column is jsonb; the type used to bind a json.dumps string, so every insert
        raised DatatypeMismatchError. Nothing noticed because nothing ever wrote a row."""
        from app.db_types import EmbeddingType

        bound = EmbeddingType().process_bind_param([0.1, 0.2], None)
        self.assertIsInstance(bound, list)

    def test_rows_written_before_the_fix_still_read(self):
        from app.db_types import EmbeddingType

        self.assertEqual(EmbeddingType().process_result_value("[0.5, 0.25]", None), [0.5, 0.25])


class TestRetrievalWiring(unittest.TestCase):
    def test_the_message_is_actually_used(self):
        """The regression this replaces: `message` was a parameter the function ignored.

        Checked over the AST rather than by searching the source text. The original assertion
        looked for the literal string "rank_by_similarity(message" and went red the moment the
        call was correctly moved onto a worker thread as
        `asyncio.to_thread(rank_by_similarity, message, ...)` — the behaviour it guards was
        never broken, only the spelling. A test that fails when working code is refactored
        teaches people to ignore it.

        What actually matters is that `message` reaches the ranker, however it is invoked.
        """
        import ast
        import inspect
        import textwrap

        from app.services import care_engine

        tree = ast.parse(textwrap.dedent(inspect.getsource(care_engine._retrieve_knowledge_chunks)))

        def names_in(node):
            return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}

        reached = False
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            called = names_in(call.func)
            args = call.args
            # Direct: rank_by_similarity(message, ...)
            if "rank_by_similarity" in called:
                if any("message" in names_in(a) for a in args):
                    reached = True
            # Indirect: asyncio.to_thread(rank_by_similarity, message, ...)
            elif any(isinstance(a, ast.Name) and a.id == "rank_by_similarity" for a in args):
                if any("message" in names_in(a) for a in args):
                    reached = True

        self.assertTrue(
            reached,
            "message is never passed to rank_by_similarity — retrieval is ignoring the "
            "customer's question and returning whatever was uploaded last.",
        )

    def test_an_empty_knowledge_base_short_circuits_before_loading_a_model(self):
        """Every tenant currently has zero chunks; they must not pay for an encoder load."""
        import inspect

        from app.services import care_engine

        src = inspect.getsource(care_engine._retrieve_knowledge_chunks)
        early_return = src.index("if not candidates:")
        import_line = src.index("from app.services.knowledge_search import")
        self.assertLess(early_return, import_line)




class TestPdfReflow(unittest.TestCase):
    """PDFs carry no paragraph markup — a page is positioned glyphs — so extraction returns
    a break at the end of every visual line. Feeding that to the chunker unchanged makes each
    line its own paragraph and destroys the topical grouping retrieval depends on."""

    def setUp(self):
        from app.routers.knowledge import _reflow_pdf_lines

        self.reflow = _reflow_pdf_lines

    def test_wrapped_lines_rejoin_into_one_paragraph(self):
        lines = "\n".join([
            "Lost or stolen cards. If your debit card is lost you must report it by",
            "calling the hotline, and a replacement is issued within five working",
            "days to your branch.",
        ])
        self.assertEqual(len(self.reflow(lines).split("\n\n")), 1)

    def test_a_short_final_line_still_ends_the_paragraph(self):
        """The regression: requiring a line to exceed 40 characters to end a paragraph meant
        a 12-character 'no flat fee.' did not, and the next topic was glued onto it."""
        lines = "\n".join([
            "Overdraft charges. An unarranged overdraft attracts a flat fee of 25 cedis",
            "plus interest, while an arranged overdraft is charged monthly with",
            "no flat fee.",
            "Branch opening hours. All branches open Monday to Friday from 8am until",
            "5pm, and selected branches also open on Saturday morning.",
        ])
        paragraphs = self.reflow(lines).split("\n\n")
        self.assertEqual(len(paragraphs), 2)
        self.assertTrue(paragraphs[1].startswith("Branch opening hours"))

    def test_a_full_width_line_ending_in_a_full_stop_does_not_break(self):
        """An abbreviation or a sentence that happens to end at the margin is a continuation,
        not a paragraph boundary."""
        wide = "The bank charges a fee for this service in line with the published tariff."
        lines = "\n".join([wide, wide, "and a short tail."])
        self.assertEqual(len(self.reflow(lines).split("\n\n")), 1)

    def test_blank_lines_always_separate(self):
        self.assertEqual(len(self.reflow("First topic here.\n\nSecond topic here.").split("\n\n")), 2)

    def test_empty_input(self):
        self.assertEqual(self.reflow(""), "")
        self.assertEqual(self.reflow("\n\n  \n"), "")


class TestPdfExtraction(unittest.TestCase):
    def test_scanned_pdf_is_refused_rather_than_silently_empty(self):
        """A scan is images of text with no text layer. Ingesting it would create a document
        that exists but can never be retrieved."""
        import io

        from fastapi import HTTPException
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas

        from app.routers.knowledge import _extract_pdf_text

        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        c.showPage()          # a page with no text at all
        c.save()
        with self.assertRaises(HTTPException) as ctx:
            _extract_pdf_text(buf.getvalue())
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("OCR", str(ctx.exception.detail))

    def test_corrupt_pdf_is_a_client_error_not_a_crash(self):
        from fastapi import HTTPException

        from app.routers.knowledge import _extract_pdf_text

        with self.assertRaises(HTTPException) as ctx:
            _extract_pdf_text(b"this is definitely not a pdf")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_pdf_is_listed_as_supported(self):
        import io

        from fastapi import HTTPException

        from app.routers.knowledge import _extract_text

        with self.assertRaises(HTTPException) as ctx:
            _extract_text("notes.rtf", b"x")
        self.assertIn(".pdf", str(ctx.exception.detail))


if __name__ == "__main__":
    unittest.main()


class TestSnippetTrimming(unittest.TestCase):
    """The passage is shown to the customer verbatim, so where it is cut matters."""

    def setUp(self):
        from app.services.care_engine import _rag_snippet

        self.snip = _rag_snippet

    class _C:
        def __init__(self, content):
            self.content = content

    def test_a_short_passage_is_untouched(self):
        text = "Branch hours are 8am to 5pm."
        self.assertEqual(self.snip([self._C(text)]), text)

    def test_a_long_passage_ends_on_a_sentence(self):
        """The old 200-character hard slice cut mid-word: '...plus 2 percent monthly int'."""
        text = ("Overdraft charges apply as follows. " * 12) + "Final clause here."
        out = self.snip([self._C(text)], max_len=300)
        self.assertTrue(out.endswith(".") or out.endswith("…"))
        self.assertFalse(out.endswith("int"))

    def test_no_chunks_yields_nothing(self):
        self.assertEqual(self.snip([]), "")


class TestKnowledgeIsUsedForAnyIntent(unittest.TestCase):
    """A per-intent `append_kb` flag was set on 2 of 31 intents, so a correctly retrieved
    passage was discarded for the other 29. Relevance is decided by the similarity floor
    upstream, not by which intent happened to match."""

    def test_render_no_longer_gates_on_the_flag(self):
        import inspect

        from app.services import care_engine

        src = inspect.getsource(care_engine._rule_based_reply)
        self.assertNotIn('rule.get("append_kb")', src)
        self.assertIn("published information", src)
