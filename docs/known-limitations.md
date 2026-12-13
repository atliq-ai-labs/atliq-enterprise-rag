# Known limitations

These are part of the product as released. They are documented here, in the explorer's About page and in the API
reference, so that you can plan around them.

1. **No structured or graph retrieval.** Retrieval is over document chunks only. Entities, relationships and ontologies
   are not modelled. Graph retrieval can be added in your application through an SDK connector.
2. **No end-user authentication.** API keys identify services. Access below the pipeline level is expressed in document
   metadata and enforced by filters that a trusted caller supplies (see [Access control](access-control.md)).
3. **Filters are equality and any-of only.** There are no ranges, no negation, and no OR across different keys.
4. **No reranking stage in the service.** Hybrid results are ordered by reciprocal rank fusion. Rerank in your application
   with the SDK if you need to.
5. **No document versioning or validity dates.** Re-ingesting a changed file replaces the previous version.
6. **Light parsing by default.** There is no OCR and no table-structure recognition unless the `docling` extra is
   installed, which the standard image does not do (`PARSER=docling` then uses the light parser). Tables in PDFs come
   out as running text.
7. **Two connectors.** Folder and crawl, plus uploads. Other sources are ingested through the SDK (custom source
   connectors) or the upload API.
8. **Customization runs in the client.** Custom stages, connectors and hooks run in your application or in an exported
   project. The service does not run custom code.
9. **Single node.** Ingestion runs in the API process. There is no clustering and no queue service.

## Related behaviour worth knowing

* The hash embedder (`EMBEDDING_MODEL=hash`) is an offline stand-in for tests and local development. It matches shared
  words, not meaning.
* Keyword search requires every word of the query to appear in a chunk. Short, specific queries work best for it; use the
  hybrid mode for questions.
* The embedding dimension is fixed at 384 in this version, and a collection cannot change its chunk settings or its
  embedding model.
