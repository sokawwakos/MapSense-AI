const paths: Record<string,string> = {
  home:"M3 10 12 3l9 7v11h-6v-7H9v7H3Z",
  library:"M3 20V4h4v16zM10 4v16m4-15 4-1 4 15-4 1Z",
  pro:"m2 8 10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5",
  explore:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM17 7l-3 7-7 3 3-7z",
  assistant:"M8 19l-5 3 1-6a9 9 0 0 1 8-14c13 0 13 19-4 17ZM8 10v2m4-5v8m4-6v4",
  know:"M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16m6-14v16",
  accessible:"M10 4a2 2 0 1 0 4 0 2 2 0 1 0-4 0ZM3 8l9 2 9-2m-9 2v5l-5 7m5-7 5 7",
  mic:"M9 5a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0zM5 11a7 7 0 0 0 14 0m-7 7v4",
  send:"M12 20V4m-7 7 7-7 7 7", close:"M6 6l12 12M6 18 18 6",
  repeat:"M3 4v6h6M3 10a9 9 0 1 1 1 7",stop:"M5 5h14v14H5z",
  audio:"M3 9h4l5-5v16l-5-5H3zM16 8q4 4 0 8m3-11q6 7 0 14",
  import:"M4 15v6h16v-6M12 3v13m-5-5 5 5 5-5",
  edit:"M3 21l1-5L17 3l4 4-13 13zM14 6l4 4",
  relation:"M9 14l6-5m-4-2 3-3a5 5 0 0 1 7 7l-3 3M6 10l-3 3a5 5 0 0 0 7 7l3-3",
  generate:"M12 2q1 9 10 10-9 1-10 10-1-9-10-10Q11 11 12 2Z",
  preview:"M2 12Q12-4 22 12 12 28 2 12ZM9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0Z"
};
export default function Glyph({name}:{name:string}) {
  return <svg className="ms-icon" aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]}/></svg>;
}
