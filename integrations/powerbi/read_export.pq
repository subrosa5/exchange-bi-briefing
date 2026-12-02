// Создай пустой запрос ReadExport и вставь эту функцию в расширенный редактор.
// FolderPath — путь к одному полностью опубликованному выпуску.
(FolderPath as text, FileName as text) as table =>
let
    Path = Text.TrimEnd(FolderPath, {"/", "\"}) & "/" & FileName,
    Source = Csv.Document(File.Contents(Path), [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),
    Headers = Table.PromoteHeaders(Source, [PromoteAllScalars=true])
in
    Headers
