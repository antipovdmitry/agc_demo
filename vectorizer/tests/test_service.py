import unittest
from unittest.mock import MagicMock, patch
from fastapi import HTTPException
from chromadb.errors import NotFoundError

# Не грузим веса в модульных тестах; живые эмбеддинги проверяет live_services.py.
with patch('threading.Thread.start'):
    import main as service

class VectorizerTests(unittest.TestCase):
    def test_document_and_query_use_different_normalized_prefixes(self):
        model=MagicMock();model.encode.return_value=[[1.,0.]]
        with patch.object(service,'_model',model), patch.object(service,'EMBED_DOC_PREFIX','passage:'), patch.object(service,'EMBED_QUERY_PREFIX','query: '):
            service.embed(['text'],'document')
            service.embed(['text'],'query')
        self.assertEqual(model.encode.call_args_list[0].args[0],['passage: text'])
        self.assertEqual(model.encode.call_args_list[1].args[0],['query: text'])
        self.assertTrue(model.encode.call_args.kwargs['normalize_embeddings'])

    def test_chroma_outage_is_not_missing_collection(self):
        with patch.object(service,'chroma',side_effect=ConnectionError('offline')):
            with self.assertRaises(HTTPException) as error:
                service.retrieve(service.RetrieveBody(collection='test',query='query'))
        self.assertEqual(error.exception.status_code,502)

    def test_missing_collection_is_404(self):
        client=MagicMock();client.get_collection.side_effect=NotFoundError('missing')
        with patch.object(service,'chroma',return_value=client):
            with self.assertRaises(HTTPException) as error:
                service.retrieve(service.RetrieveBody(collection='test',query='query'))
        self.assertEqual(error.exception.status_code,404)

    def test_delete_outage_is_not_missing_collection(self):
        with patch.object(service,'chroma',side_effect=ConnectionError('offline')):
            with self.assertRaises(HTTPException) as error: service.delete_collection('test')
        self.assertEqual(error.exception.status_code,502)

    def test_retrieve_clamps_top_k_and_computes_similarity(self):
        col=MagicMock();col.count.return_value=2
        col.query.return_value={'ids':[['a','b']], 'documents':[['aa','bb']], 'metadatas':[[{},{}]], 'distances':[[.1,.4]]}
        client=MagicMock();client.get_collection.return_value=col
        with patch.object(service,'chroma',return_value=client), patch.object(service,'embed',return_value=[[1.,0.]]):
            result=service.retrieve(service.RetrieveBody(collection='test',query='query',top_k=100))
        self.assertEqual(col.query.call_args.kwargs['n_results'],2)
        self.assertAlmostEqual(result['hits'][0]['similarity'],.9)

if __name__ == '__main__': unittest.main()
