#//@ python: 3.13
import mimetypes

kind = mimetypes.guess_type("a.txt")[0]  #~ mimetypes-guess-file-type
both = mimetypes.guess_type("a.gz")
