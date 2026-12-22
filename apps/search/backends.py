"""
Haystack's ORM-based simple backend, restricted to what each search index exposes.

The stock ``SimpleSearchBackend`` searches ``model.objects`` directly. It ignores
the index's ``index_queryset()``, and it can't apply SearchQuerySet filters (its
query builder turns filter values into search terms). So with it, storefront
listings showed every product, child variants and non-public products included.

This backend searches ``index.index_queryset()`` instead. For products that is
Oscar's ``Product.objects.browsable()``: public parents and standalones. Queries
still run in the current tenant's schema.

Every word of the query must match. A word matches a record if it appears in one
of the record's text fields, or in what the index's optional
``related_term_filter(term)`` returns. The product index uses that hook so a
parent product can be found by its public variants' titles and attribute values.
"""
from functools import reduce

from django.db.models import Q
from haystack import connections
from haystack.backends import log_query
from haystack.backends.simple_backend import SimpleEngine, SimpleSearchBackend
from haystack.models import SearchResult
from haystack.utils import get_model_ct_tuple

TEXT_FIELD_TYPES = ('TextField', 'CharField', 'SlugField')


class BrowsableSimpleSearchBackend(SimpleSearchBackend):

    def get_index(self, model):
        return connections[self.connection_alias].get_unified_index().get_index(model)

    def base_queryset(self, model):
        # Keep the model's default ordering, as the stock backend did (listing order unchanged).
        return self.get_index(model).index_queryset(using=self.connection_alias).order_by(*model._meta.ordering)

    def term_filter(self, model, term):
        queries = [Q(**{'%s__icontains' % field.name: term}) for field in model._meta.fields
                   if not hasattr(field, 'related') and field.get_internal_type() in TEXT_FIELD_TYPES]
        related = getattr(self.get_index(model), 'related_term_filter', None)
        if related is not None:
            queries.append(related(term))
        return reduce(lambda x, y: x | y, queries) if queries else None

    @log_query
    def search(self, query_string, **kwargs):
        hits = 0
        results = []
        result_class = kwargs.get('result_class') or SearchResult
        models = kwargs.get('models') or connections[self.connection_alias].get_unified_index().get_indexed_models()

        if not query_string:
            return {'results': results, 'hits': hits}

        for model in models:
            qs = self.base_queryset(model)
            if query_string != '*':
                # Every term must match. (The stock backend kept only the last term's matches.)
                for term in query_string.split():
                    term_q = self.term_filter(model, term)
                    qs = qs.filter(term_q) if term_q is not None else qs.none()
                # Related matches (several variants of one product) join rows in; list each record once.
                qs = qs.distinct()

            hits += qs.count()
            for match in qs:
                match.__dict__.pop('score', None)
                app_label, model_name = get_model_ct_tuple(match)
                result = result_class(app_label, model_name, match.pk, 0, **match.__dict__)
                result._model = match.__class__
                result._object = match
                results.append(result)

        return {'results': results, 'hits': hits}


class BrowsableSimpleEngine(SimpleEngine):
    backend = BrowsableSimpleSearchBackend
