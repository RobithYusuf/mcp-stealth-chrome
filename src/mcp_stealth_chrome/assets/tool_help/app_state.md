Read the state a React, Vue 2 or Vue 3 app keeps behind an element, without calling any of its code.

Read this instead of the DOM when the DOM lags the app (a word list between two renders, a table
drawn from a store). From the element (a snapshot ref, a CSS selector, or the whole page when both
are left out) it walks the app's components, nearest first (or from the root down when the element
is the app's container), and lists the large arrays, objects and long strings it finds, each with a
path and a short preview. Pass a path as `path` to read that value in full.

Where it reads from: React fibers (props, class state and the hook chain, and context providers'
values), Vue 3 component instances (props, setup state, data; Pinia and Vuex when installed) and
Vue 2 instances (props, data, Vuex). Paths look like react:2.hooks[3].words[0]: the third component
up from the element, its fourth hook, a key, an item (vue3:0.props.rows, vue2:store.state.cart).
Reading only: no setter, hook, render function, method or computed value is called, and a getter
is shown as "[getter, not called]". The page's world is used for one read and nothing is left in it.

What it cannot see, said in the result when it matters: production React keeps its fibers but
minifies component names to short letters; Vue 3 production builds set no __vueParentComponent, so
components are found through the mounted vnode tree, and a <script setup> component keeps its
refs inside the render function (no setup state to read); Angular, Svelte and Preact are named when
their markers are on the page but are not read; no framework found is said plainly and is not proof
that the page holds no state. Page state is a snapshot of one moment: a framework that has not
finished rendering shows the values it has.

Args:
    ref: element ref from browser_snapshot.
    selector: CSS selector. With neither, the page body.
    path: a path from an earlier overview, read in full (up to the limits below).
    depth: how many levels of a path's value to expand (default 3, 1 to 12); deeper values are a
        short summary and the result lists where it cut.
    limit: items shown per array or object when reading a path (default 50, 1 to 10000); the result
        says how many there were.
    max_chars: the most characters of value returned for a path (default 20000, 200 to 200000).
    min_size: the overview lists arrays, objects, Maps and Sets of at least this many items
        (default 10); strings of 300 characters or more are listed too.
    reveal_values: values under secret-named keys (token, password, session, auth, cookie, ...)
        read "*** (N chars)" because tool output lands in the transcript, whatever depth they sit at;
        a credential under another name is not recognized. True shows them. "body" shows values
        under a secret-named parent and keeps those whose own key is secret-named hidden.

allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
    the masks hide. True runs it anyway, and the result says it is unchecked.
