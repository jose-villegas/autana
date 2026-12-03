"""Hand objects with large arrays to worker processes through one file they map instead of pickling them per task."""
import mmap
import pickle

# Aligned buffers let NumPy views of the mapping meet any dtype's alignment.
BUFFER_ALIGNMENT = 64


def write_mapped(path, value):
    """Pickle `value` to `path` with its buffers out of band, aligned; return the layout `read_mapped` needs."""
    spans = []
    with path.open("wb") as stream:
        def buffer(view):
            stream.write(bytes(-stream.tell() % BUFFER_ALIGNMENT))
            start = stream.tell()
            stream.write(view.raw())
            spans.append((start, stream.tell()))

        graph = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL, buffer_callback=buffer)
        offset = stream.tell()
        stream.write(graph)
    return offset, spans


def read_mapped(path, layout):
    """The value `write_mapped` wrote, its arrays private writable views of the mapped file."""
    offset, spans = layout
    with path.open("rb") as stream:
        # The arrays' views keep the mapping alive after the file closes.
        data = memoryview(mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_COPY))
        stream.seek(offset)
        return pickle.load(stream, buffers=(data[start:end] for start, end in spans))
