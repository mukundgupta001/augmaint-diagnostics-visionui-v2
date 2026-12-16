import React, { useEffect, useState } from "react";
import { fetchBlobUrl, needsAuthFetch } from "./api.js";

// <img> that works behind the Cognito authorizer: inside the Augmaint shell the image is fetched with the token.
export default function AuthImg({ src, path, ...rest }) {
  const [url, setUrl] = useState(needsAuthFetch() ? "" : src);
  useEffect(() => {
    if (!needsAuthFetch()) { setUrl(src); return undefined; }
    let dead = false, made = "";
    fetchBlobUrl(path).then((u) => { made = u; if (!dead) setUrl(u); }).catch(() => !dead && setUrl(""));
    return () => { dead = true; if (made) URL.revokeObjectURL(made); };
  }, [src, path]);
  return url ? <img src={url} {...rest} /> : null;
}
