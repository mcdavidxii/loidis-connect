# Mileage checker

Use this local diagnostic to compare the route between two saved CareLineLive locations. It calculates one driving leg in the direction entered.

The sidebar separates **Local mileage** from **Public comparison**. The two forms keep their own values while switching views. Reloading clears the comparison. Neither form updates saved pins.

## Use saved pins

1. Start the local road maps per the [routing guide](../tools/routing/README.md).
2. From the repository root, run `python3 -B tools/mileage_check/check.py` and open `http://127.0.0.1:8787`.
3. Type at least two characters of a client name in either field, then choose the client from the suggestions. The checker uses the client's saved CareLineLive pin. You can also enter a full address with its postcode or paste latitude and longitude. A postcode on its own resolves only when the snapshot has one distinct pin for it.
4. Enter CareLineLive's mileage for the same journey to see the difference. Use **Compare alternate pins** to repeat the local calculation with independently obtained coordinates.

The default snapshot is `data/private/trial/api_raw`. The checker reads the saved client preferred addresses and the saved carer address records. Pass `--snapshot-dir` to use an updated local snapshot under `data/private`. Routing uses loopback OSRM servers for Dorset on port 5001 and West Yorkshire on port 5002. Use `--dorset-port` and `--leeds-port` if your local servers use different ports.

Compare the same direction, locations and transport mode. CareLineLive's location fidelity may use a postcode, full address or its saved geocoded pin. Even with matching pins, Google Maps and the local OpenStreetMap router can choose different road routes. The mileage report may also include home journeys and travel rules that a single-leg check does not cover. [CareLineLive mileage settings](https://support.carelinelive.com/hc/en-us/articles/5947875699871-Mileage-Settings)

## Public Google Maps checks

Use the separate Google panel with **public locations only**. It opens directions from typed addresses or coordinates without an API key. The local server checks for saved private locations before it prepares a Google Maps link. The public panel does not copy inputs from the private panel. [Google Maps URLs](https://developers.google.com/maps/documentation/urls/get-started)

For automatic public geocoding and distances, run `python3 -B tools/mileage_check/check.py --google` in a terminal. Enter a key at the hidden prompt with Geocoding API and Routes API enabled. These calls use Google Maps Platform billing. The checker keeps the key in process memory. [Google Geocoding](https://developers.google.com/maps/documentation/geocoding/guides-v3/requests-geocoding) · [Google Routes](https://developers.google.com/maps/documentation/routes/compute_route_directions)

Run the checker on your own computer. It binds to loopback, refuses cross-origin requests and keeps names, addresses, pins and results out of request logs. The local audit line records the time and type of completed lookup.
