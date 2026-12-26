"""Read individual business payloads without weakening the event-chain gate."""
import json


def rows(conn, kinds, validate=None, *, relevant=None, task_id=None):
    """Only scope by row owner for task-local reads. Cross-task audits need all rows."""
    from .read_snapshot import get_snapshot

    valid, problems = [], []
    kind_tuple = tuple(kinds)
    source = None
    snap = get_snapshot(conn)
    if snap is not None:
        if task_id is not None:
            source = snap.get_task_events(task_id, kind_tuple)
        elif len(kind_tuple) == 1:
            source = snap.all_events_of_type(kind_tuple[0])
    if source is None:
        marks = ','.join('?' for _ in kind_tuple)
        query = f'SELECT * FROM events WHERE event_type IN ({marks})'
        args = kind_tuple
        if task_id is not None:
            query += ' AND task_id=?'
            args += (task_id,)
        source = conn.execute(query + ' ORDER BY sequence', args)
    for row in source:
        value = None
        try:
            value = json.loads(row['payload_json'])
            if not isinstance(value, dict):
                raise ValueError('payload must be an object')
            if validate:
                validate(row['event_type'], value)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            if relevant and not relevant(row, value):
                continue
            problems.append({'event_id': row['event_id'], 'sequence': row['sequence'],
                             'event_type': row['event_type'], 'reason': str(exc)[:240]})
        else:
            if relevant is None or relevant(row, value):
                valid.append(dict(row, value=value))
    return valid, problems
