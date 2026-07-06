from kiteconnect import KiteConnect
kite = KiteConnect(api_key="jzq8nqvhmfr3mek6")
print(kite.login_url())
request_token =input("input request token: ")
data = kite.generate_session(request_token, api_secret="h3o8biid37szy0e5cp8ej898h9f3ks9k")

with open("access_token.txt", "w") as f:
    f.write(data["access_token"])