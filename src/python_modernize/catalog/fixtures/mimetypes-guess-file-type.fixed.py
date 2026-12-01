import mimetypes

kind = mimetypes.guess_file_type("a.txt")
both = mimetypes.guess_type("a.gz")
