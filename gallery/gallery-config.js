/* =========================================================================
   PHOTO GALLERY SETTINGS  (gallery/index.html)
   Photos live in Google Drive. A Google Sheet lists the galleries, one row
   per event. Step-by-step set-up: gallery/SETUP.md

   While apiKey or sheet is empty, the gallery shows a SAMPLE gallery made
   from images already on this site, so you can see the design.
   ========================================================================= */
window.GALLERY_CONFIG = {
    // Name shown at the top of every gallery, and on the cover
    brand: 'Nexus CAD Studio',
    tagline: 'Photo Galleries',

    // Google API key (Google Cloud console → APIs & Services → Credentials).
    // Turn on "Google Drive API" and "Google Sheets API" for it, and restrict it
    // to your website address. This key is meant to be public: it can only read
    // files that are already shared "Anyone with the link".
    apiKey: '',

    // The Google Sheet that lists the galleries: paste its link (or just its ID).
    // Share it as "Anyone with the link → Viewer".
    sheet: '',
    sheetTab: 'Galleries',

    // Photo order inside each collection:
    //   'name'  by file name (IMG_0001, IMG_0002 ...)  ← camera order from one camera
    //   'taken' by the time the photo was taken          ← best when several cameras/phones
    sortPhotos: 'name',

    // Photos sitting directly in the event folder (not in a sub-folder) form this collection
    rootCollectionName: 'Highlights',

    // Seconds per photo in the slideshow
    slideshowSeconds: 4,

    // Optional: galleries written here instead of (or as well as) the sheet.
    // { title: 'Camporee 2026', date: '2026-12-20', location: 'Kenya', folder: '<Drive folder link>' }
    galleries: []
};
