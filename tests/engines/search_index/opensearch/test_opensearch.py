"""Today's search index, OpenSearch: what it asks of the cluster."""


def requests_sent(index, monkeypatch) -> list[str]:
    """The HTTP methods the index's client sends from now on."""
    sent = []
    real = index.client.transport.perform_request
    monkeypatch.setattr(index.client.transport, "perform_request",
                        lambda method, url, *args, **kwargs: sent.append(method) or real(method, url, *args, **kwargs))
    return sent


def test_ensuring_an_index_that_is_there_only_reads(os_target, monkeypatch):
    # writing the search pipeline changes the cluster's state each time, and the outbox ensures the index every batch
    os_target.ensure()
    sent = requests_sent(os_target, monkeypatch)
    os_target.ensure()
    assert sent and set(sent) <= {"HEAD", "GET"}


def test_dropping_takes_the_pipeline_too_and_ensuring_makes_both_again(os_target):
    os_target.drop()
    assert not os_target.client.indices.exists(index=os_target.index) and not os_target._has_pipeline()
    os_target.ensure()
    assert os_target.client.indices.exists(index=os_target.index) and os_target._has_pipeline()
